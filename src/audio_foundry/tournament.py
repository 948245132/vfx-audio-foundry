"""Private SQLite tournament state and explicitly projected public ballots.

A Tournament instance is a stateless handle, safe to reopen on every request.
Never serve the database, snapshots, candidate dictionaries or worker output.
"""
from collections import Counter
from contextlib import closing
import hashlib
import json
import os
from pathlib import Path
import re
import secrets
import shutil
import sqlite3
import tempfile
import time

from . import HOME, agents, run_dsp
from .contracts import QUOTAS, ROUTES
from .sources import file_sha256, save_json

A, B, FINALS = "BLIND_SET_A", "BLIND_SET_B", "FINALS_4_TO_1"
CHAMPION, FEEDBACK, DEFENSE = "ROUND_1_CHAMPION", "FEEDBACK", "DEFENSE_BALLOT"
LOCKED, RESET = "LOCKED_FINAL", "SOURCE_RESET_REQUIRED"


class Conflict(ValueError):
    """Invalid transition, stale version, or incompatible idempotency key (HTTP 409)."""


class Busy(Conflict):
    """Generation, evolution or export still owns this tournament."""


def _json(value):
    return json.dumps(value, ensure_ascii=False, allow_nan=False, sort_keys=True, separators=(",", ":"))


def _token():
    return secrets.token_urlsafe(16)


def _public_ballot(state):
    ballot = state["ballot"]
    if ballot is None:
        return None
    public = {k: state[k] for k in ("stage", "round_id", "cycle_id", "state_version")}
    public.update({k: ballot[k] for k in ("ballot_id", "selection_count", "matched_lufs")})
    public["slots"] = [{k: slot[k] for k in ("key", "blind_slot_token", "matched_token", "mastered_token")}
                       for slot in ballot["slots"]]
    return public


def _public_state(state):
    if state["ballot"]:
        return _public_ballot(state)
    result = {k: state[k] for k in ("stage", "cycle_id", "round_id", "state_version", "defense_streak",
                                    "champion_id")}
    if state["stage"] == CHAMPION:
        result["reveal"] = [{k: state["takes"][tid][k] for k in (
            "take_id", "assigned_pool", "scores", "total_score", "source_ids")}
            for tid in state["first_round"]]
        result["ballot_results"] = state["results"]
    if state["champion_id"] and state.get("agent_trace"):
        result["agent_trace"] = agents.public_trace(state["agent_trace"])
    return result


def _eligible(take):
    if not take["hard_gate"]["passed"] or take["route"] != ROUTES[0]:
        raise ValueError("ineligible take")
    if file_sha256(take["file_path"]) != take["sha256"]:
        raise ValueError("master integrity failure")
    if file_sha256(take["recipe_path"]) != take["recipe_sha256"]:
        raise ValueError("recipe integrity failure")
    recipe = json.loads(Path(take["recipe_path"]).read_bytes())
    if (recipe["source_ids"] != take["source_ids"] or
            recipe["assigned_pool"] != take["assigned_pool"] or
            set(take["source_sha256s"]) != {l[k] for l in recipe["layers"]
                                           for k in ("source_sha256", "raw_sha256")}):
        raise ValueError("source provenance mismatch")
    return recipe


def style_mix(state):
    """The complete reusable part of a locked recipe. No source or output paths."""
    if state["stage"] != LOCKED:
        raise Conflict("unlocked style")
    if state.get("style_mix"):
        return state["style_mix"]
    recipe = _eligible(state["takes"][state["champion_id"]])
    return {l["role"]: {k: l[k] for k in ("gain_db", "pitch")} for l in recipe["layers"]}


def _ensure_storage(db):
    # Individual statements preserve the caller's existing SQLite transaction.
    db.execute("CREATE TABLE IF NOT EXISTS arena_runs("
               "tid TEXT, run_id TEXT, PRIMARY KEY(tid,run_id))")
    db.execute("CREATE TABLE IF NOT EXISTS saved_styles(tid TEXT PRIMARY KEY, profile TEXT NOT NULL)")


def _run_owners(db, home):
    """Include earlier cycles lost from takes, without trusting user-supplied vote keys."""
    owners = {}
    for tid, run_id in db.execute("SELECT tid,run_id FROM arena_runs"):
        owners.setdefault(run_id, set()).add(tid)
    # Only create, new-cycle and start-defense produce these two stages.
    for tid, key in db.execute("SELECT tid,request_key FROM receipts WHERE "
                               "json_extract(result,'$.stage') IN (?,?)", (A, DEFENSE)):
        if re.fullmatch("[a-f0-9]{32}", key):
            owners.setdefault(key, set()).add(tid)
    for tid, encoded in db.execute("SELECT tid,state FROM tournaments"):
        for take in json.loads(encoded).get("takes", {}).values():
            for field in ("file_path", "recipe_path"):
                path = Path(take[field])
                if path.parent.parent == home / "runs":
                    owners.setdefault(path.parent.name, set()).add(tid)
    return owners


def _managed(home, kind, name):
    path = home / kind / name
    if (not re.fullmatch(r"[0-9a-f]{32}|[a-zA-Z0-9_-]{16}", name)
            or path.parent.is_symlink() or path.is_symlink() or path.resolve() != path
            or (path.exists() and (not path.is_dir() or path.is_mount()))):
        raise ValueError("unsafe tournament path")
    return path


def delete_tournament(tid, db_path=HOME / "foundry.db", *, jobs=()):
    """Detach only exclusive directories on the same volume, undoing moves on rollback."""
    if not isinstance(tid, str) or not re.fullmatch(r"[a-f0-9]{32}", tid):
        raise ValueError("invalid tournament id")
    if any(j["tournament_id"] == tid and j["status"] in ("queued", "running") for j in jobs):
        raise Busy
    path = Path(db_path).absolute()
    if not path.is_file():
        raise KeyError(tid)
    if path.resolve() != path:
        raise ValueError("unsafe database path")
    home = path.parent
    moved, staging, archive_created = [], None, None

    def move(src, dst):
        os.rename(src, dst)
        moved.append((src, dst))

    with closing(sqlite3.connect(path, timeout=30, isolation_level=None)) as db:
        db.execute("BEGIN IMMEDIATE")
        try:
            row = db.execute("SELECT state FROM tournaments WHERE tid=?", (tid,)).fetchone()
            if not row:
                raise KeyError(tid)
            _ensure_storage(db)
            state = json.loads(row[0])
            folder = _managed(home, "tournaments", tid)
            paths = [folder, _managed(home, "exports", tid)]
            paths.extend(_managed(home, "runs", rid) for rid, owners in _run_owners(db, home).items()
                         if owners == {tid})
            tables = {r[0] for r in db.execute("SELECT name FROM sqlite_master WHERE type='table'")}
            cfg = (db.execute("SELECT config FROM arena_projects WHERE tid=?", (tid,)).fetchone()
                   if "arena_projects" in tables else None)
            if state["stage"] == LOCKED:
                config = json.loads(cfg[0]) if cfg else {}
                profile = dict(id=tid, name=config.get("vfx", {}).get("name", tid[:6]),
                               description=config.get("description", ""), category=config.get("category", "light_cast"),
                               anchors=state["anchors"], mix=style_mix(state))
                db.execute("INSERT INTO saved_styles VALUES(?,?)", (tid, _json(profile)))
            anchor = folder / "style_anchors.json"
            if anchor.is_symlink() or (anchor.exists() and not anchor.is_file()):
                raise ValueError("unsafe anchors")
            if anchor.is_file():
                archive = _managed(home, "anchors", tid)
                archive.mkdir(parents=True, exist_ok=False)
                archive_created = archive
                move(anchor, archive / anchor.name)
            staging = Path(tempfile.mkdtemp(prefix=".delete-", dir=home))
            for i, directory in enumerate(paths):
                if directory.exists():
                    move(directory, staging / str(i))
            for table in ("tokens", "ballots", "receipts", "cooldown", "arena_runs",
                          "arena_projects", "tournaments"):
                if table in tables:
                    db.execute(f"DELETE FROM {table} WHERE tid=?", (tid,))
            db.commit()
        except BaseException:
            for src, dst in reversed(moved):
                os.rename(dst, src)
            if staging:
                staging.rmdir()
            if archive_created:
                archive_created.rmdir()
            db.rollback()
            raise
    # Destructive cleanup starts only once SQLite has committed.
    # External filesystems (e.g. macOS ExFAT) may synthesize ._ sidecars during deletion.
    cleaned = False
    for _ in range(3):
        try:
            for sidecar in list(staging.rglob("._*")):
                try:
                    sidecar.unlink()
                except OSError:
                    pass
            shutil.rmtree(staging)
            cleaned = True
            break
        except OSError:
            if not staging.exists():
                cleaned = True
                break
            time.sleep(0.05)
    if not cleaned:
        return dict(deleted=True, tournament_id=tid, cleanup_pending=True)
    try:
        (home / ("._" + staging.name)).unlink(missing_ok=True)
    except OSError:
        pass
    return dict(deleted=True, tournament_id=tid)


class Tournament:
    def __init__(self, db_path=HOME / "foundry.db", tournament_id="default"):
        if not re.fullmatch(r"[A-Za-z0-9_-]{1,96}", tournament_id):
            raise ValueError("invalid tournament_id")
        self.id = tournament_id
        self.db = Path(db_path).resolve()
        self.folder = self.db.parent if self.id == "default" else self.db.parent / "tournaments" / self.id
        self.db.parent.mkdir(parents=True, exist_ok=True)
        with closing(self._connect()) as db:
            db.executescript("""
                CREATE TABLE IF NOT EXISTS tournaments(
                    tid TEXT PRIMARY KEY, version INTEGER NOT NULL, state TEXT NOT NULL);
                CREATE TABLE IF NOT EXISTS receipts(
                    tid TEXT, request_key TEXT, digest TEXT NOT NULL, result TEXT NOT NULL,
                    PRIMARY KEY(tid, request_key));
                CREATE TABLE IF NOT EXISTS cooldown(
                    tid TEXT, cycle INTEGER, kind TEXT, value TEXT,
                    PRIMARY KEY(tid, kind, value));
            """)
            _ensure_storage(db)

    def _connect(self):
        return sqlite3.connect(self.db, isolation_level=None, timeout=30)

    def _load(self, db):
        row = db.execute("SELECT state FROM tournaments WHERE tid=?", (self.id,)).fetchone()
        if row is None:
            raise Conflict("tournament not found")
        return json.loads(row[0])

    def _read(self):
        with closing(self._connect()) as db:
            return self._load(db)

    def _transition(self, op, payload, version, key, edit):
        if type(version) is not int or version < 0 or not isinstance(key, str) or not key.strip():
            raise ValueError("state_version and idempotency_key required")
        digest = hashlib.sha256(_json([op, version, payload]).encode()).hexdigest()
        with closing(self._connect()) as db, db:
            db.execute("BEGIN IMMEDIATE")
            receipt = db.execute("SELECT digest,result FROM receipts WHERE tid=? AND request_key=?",
                                 (self.id, key)).fetchone()
            if receipt:
                if receipt[0] != digest:
                    raise Conflict("idempotency key reused for a different request")
                result = json.loads(receipt[1])
                if ("reveal" in result or "agent_trace" in result) and self._load(db)["ballot"]:
                    raise Conflict("a new blind ballot is active")
            else:
                row = db.execute("SELECT version,state FROM tournaments WHERE tid=?", (self.id,)).fetchone()
                if version != (row[0] if row else 0) or (op == "create") != (row is None):
                    raise Conflict("stale tournament version")
                state = json.loads(row[1]) if row else dict(tournament_id=self.id, cycle_id=0, anchors=[])
                edit(db, state)
                state["state_version"] = version + 1
                result = _public_state(state)
                db.execute("INSERT OR REPLACE INTO tournaments VALUES(?,?,?)",
                           (self.id, version + 1, _json(state)))
                db.execute("INSERT INTO receipts VALUES(?,?,?,?)", (self.id, key, digest, _json(result)))
        # The database is authoritative. Read the latest committed version under
        # the same writer lock so a late exporter cannot overwrite a newer snapshot.
        self.export_snapshots()
        return result

    def export_snapshots(self):
        with closing(self._connect()) as db, db:
            db.execute("BEGIN IMMEDIATE")
            state = self._load(db)
            snapshot = {k: v for k, v in state.items() if k not in ("anchors", "ballot")}
            snapshot["ballot"] = _public_ballot(state)
            save_json(self.folder / "tournament_state.json", snapshot)
            save_json(self.folder / "style_anchors.json", dict(tournament_id=self.id,
                      state_version=state["state_version"], anchors=state["anchors"]))

    def get_active_ballot(self):
        return _public_ballot(self._read())

    def get_state(self):
        return _public_state(self._read())

    def get_champion(self):
        """Private renderer input, never an HTTP response."""
        state = self._read()
        if state["ballot"] or not state["champion_id"]:
            raise Conflict("champion unavailable")
        return dict(state["takes"][state["champion_id"]],
                    round_id=state["round_id"], cycle_id=state["cycle_id"],
                    heard_sha256s=[t["sha256"] for t in state["takes"].values()])

    def resolve_audio(self, token, *, ballot_id=None):
        """Return bytes only. Use audio/wav and Cache-Control: no-store on the route."""
        state = self._read()
        ballot = state["ballot"]
        if ballot and (ballot_id is None or ballot_id == ballot["ballot_id"]):
            for slot in ballot["slots"]:
                if token == slot["matched_token"]:
                    item = slot["copy"]
                elif token == slot["mastered_token"]:
                    item = state["takes"][slot["take_id"]]
                else:
                    continue
                data = Path(item["file_path"]).read_bytes()
                if hashlib.sha256(data).hexdigest() != item["sha256"]:
                    raise Conflict("audio integrity failure")
                return data
        raise Conflict("unknown or expired media token")

    def _ballot(self, state, stage, ids):
        ids = list(ids)
        secrets.SystemRandom().shuffle(ids)
        takes = [state["takes"][tid] for tid in ids]
        ballot_id = _token()
        copies = run_dsp("build_loudness_matched_copies", takes=takes,
                         output_dir=str(self.folder / "listening" / ballot_id),
                         ceiling_dbtp=state["ceiling"])
        slots = [dict(key=i, take_id=tid, copy=matched, blind_slot_token=_token(),
                      matched_token=_token(), mastered_token=_token())
                 for i, (tid, matched) in enumerate(zip(ids, copies["copies"]), 1)]
        state.update(stage=stage, ballot=dict(ballot_id=ballot_id, slots=slots,
                     selection_count=2 if stage in (A, B) else 1, matched_lufs=copies["matched_lufs"]))

    def _track(self, db, state, takes):
        """Include rejected, reserve and redrawn samples in the cycle's source union."""
        for kind, field in (("id", "source_ids"), ("sha256", "source_sha256s")):
            values = {v for take in takes for v in take[field]}
            if not values or not all(isinstance(v, str) and v for v in values):
                raise ValueError("source provenance required")
            blocked = db.execute("SELECT value FROM cooldown WHERE tid=? AND kind=?", (self.id, kind))
            if any(row[0] in values for row in blocked):
                raise Conflict("source on cooldown")
            state[field] = sorted(set(state[field]) | values)

    def _cycle(self, db, state, batch):
        if state["cycle_id"] and state["stage"] != RESET:
            raise Conflict("cycle reset unavailable")
        promoted = batch["promoted"]
        if (Counter(t["assigned_pool"] for t in promoted) != QUOTAS or
                len({t["take_id"] for t in promoted}) != 10 or len({t["sha256"] for t in promoted}) != 10):
            raise ValueError("ten distinct 4/4/2 takes required")
        if any(t not in batch["candidates"] for t in promoted):
            raise ValueError("promotion not in batch")
        state.update(cycle_id=state["cycle_id"] + 1, round_id=1, defense_streak=0, champion_id=None,
                     takes={}, source_ids=[], source_sha256s=[], finalists=[], results=[], feedback="",
                     agent_trace=batch.get("agent_trace", []),
                     first_round=[t["take_id"] for t in promoted])
        self._track(db, state, batch["candidates"])
        for take in promoted:
            recipe = _eligible(take)
            if recipe["vfx_timeline"] != batch["vfx_timeline"]:
                raise ValueError("inconsistent batch timeline")
            state["takes"][take["take_id"]] = take
        state["ceiling"] = batch["vfx_timeline"]["loudness_spec"]["max_true_peak_dbtp"]
        group_a, group_b = [], []
        for pool, n in QUOTAS.items():
            ids = [t["take_id"] for t in promoted if t["assigned_pool"] == pool]
            secrets.SystemRandom().shuffle(ids)
            group_a.extend(ids[:n // 2])
            group_b.extend(ids[n // 2:])
        state["group_b"] = group_b
        self._ballot(state, A, group_a)

    def create(self, batch, *, idempotency_key="create"):
        return self._transition("create", batch, 0, idempotency_key,
                                lambda db, state: self._cycle(db, state, batch))

    def start_new_cycle(self, batch, *, state_version, idempotency_key):
        return self._transition("cycle", batch, state_version, idempotency_key,
                                lambda db, state: self._cycle(db, state, batch))

    def get_cooldown(self):
        """Pass the result via **kwargs to run_generation_pipeline on a source reset."""
        with closing(self._connect()) as db:
            rows = db.execute("SELECT kind,value FROM cooldown WHERE tid=? ORDER BY value", (self.id,)).fetchall()
        return dict(exclude_source_ids=[v for k, v in rows if k == "id"],
                    exclude_sha256s=[v for k, v in rows if k == "sha256"])

    def _defense_result(self, db, state, action, selected):
        previous = state["champion_id"]
        if action == "veto_all":
            state["defense_streak"] = 0
        else:
            state["champion_id"] = selected
            state["defense_streak"] = state["defense_streak"] + 1 if previous == selected else 0
        if action == "finalize" or state["defense_streak"] >= 2:
            state["stage"] = LOCKED
        elif state["round_id"] >= 3:
            state["stage"] = RESET
            for kind, field in (("id", "source_ids"), ("sha256", "source_sha256s")):
                db.executemany("INSERT OR IGNORE INTO cooldown VALUES(?,?,?,?)",
                               ((self.id, state["cycle_id"], kind, v) for v in state[field]))
        else:
            state["stage"] = FEEDBACK

    @staticmethod
    def _anchor(state, action):
        take = state["takes"][state["champion_id"]]
        if state["stage"] == LOCKED:
            state["style_mix"] = style_mix(state)
        state["anchors"].append(dict(cycle_id=state["cycle_id"], round_id=state["round_id"],
                                     action=action, feedback=state["feedback"], take_id=take["take_id"],
                                     sha256=take["sha256"], metrics=take["metrics"], scores=take["scores"]))

    def submit_ballot(self, ballot_id, selections, *, state_version, idempotency_key, action="continue"):
        """Selections are distinct blind_slot_token strings, never slot keys or take IDs."""
        if not isinstance(selections, list) or not all(isinstance(t, str) for t in selections):
            raise ValueError("blind tokens required")

        def edit(db, state):
            ballot, stage = state["ballot"], state["stage"]
            if not ballot or ballot["ballot_id"] != ballot_id:
                raise Conflict("expired ballot")
            if action not in (("continue", "finalize", "veto_all") if stage == DEFENSE else ("continue",)):
                raise ValueError("invalid ballot action")
            count = 0 if action == "veto_all" else ballot["selection_count"]
            lookup = {s["blind_slot_token"]: s["take_id"] for s in ballot["slots"]}
            if len(selections) != count or len(set(selections)) != count or set(selections) - lookup.keys():
                raise ValueError("invalid ballot selection")
            winners = [lookup[token] for token in selections]
            for tid in winners:
                _eligible(state["takes"][tid])
            state["results"].append(dict(stage=stage, action=action, winners=winners,
                                         order=[s["take_id"] for s in ballot["slots"]]))
            state["ballot"] = None
            if stage in (A, B):
                state["finalists"].extend(winners)
                if stage == A:
                    self._ballot(state, B, state.pop("group_b"))
                else:
                    self._ballot(state, FINALS, state["finalists"])
            elif stage == FINALS:
                state.update(stage=CHAMPION, champion_id=winners[0])
                self._anchor(state, "champion")
            elif stage == DEFENSE:
                self._defense_result(db, state, action, winners[0] if winners else None)
                self._anchor(state, action)
            else:
                raise Conflict("invalid stage")

        return self._transition("vote", [ballot_id, sorted(selections), action], state_version,
                                idempotency_key, edit)

    def begin_feedback(self, feedback, *, state_version, idempotency_key):
        def edit(db, state):
            if state["stage"] not in (CHAMPION, FEEDBACK) or not isinstance(feedback, str):
                raise Conflict("feedback unavailable")
            state.update(stage=FEEDBACK, feedback=feedback)

        return self._transition("feedback", feedback, state_version, idempotency_key, edit)

    def start_defense(self, challengers, *, state_version, idempotency_key):
        def edit(db, state):
            if state["stage"] != FEEDBACK or state["round_id"] >= 3:
                raise Conflict("defense unavailable")
            champion = state["takes"][state["champion_id"]]
            _eligible(champion)
            heard = {t["sha256"] for t in state["takes"].values()}
            if len(challengers) != 4 or len({t["sha256"] for t in challengers} - heard) != 4:
                raise ValueError("four distinct challengers required")
            ids = [state["champion_id"]]
            for t in challengers:
                if t["take_id"] in state["takes"] or _eligible(t).get("parent_take_id") != state["champion_id"]:
                    raise ValueError("invalid challenger lineage")
                state["takes"][t["take_id"]] = t
                ids.append(t["take_id"])
            self._track(db, state, challengers)
            state.setdefault("agent_trace", []).extend(challengers[0].get("agent_trace", []))
            state["round_id"] += 1
            self._ballot(state, DEFENSE, ids)

        return self._transition("defend", challengers, state_version, idempotency_key, edit)

    def finalize(self, *, state_version, idempotency_key):
        def edit(db, state):
            if state["stage"] not in (CHAMPION, FEEDBACK):
                raise Conflict("no unlocked champion")
            _eligible(state["takes"][state["champion_id"]])
            state["stage"] = LOCKED
            self._anchor(state, "finalize")

        return self._transition("finalize", None, state_version, idempotency_key, edit)
