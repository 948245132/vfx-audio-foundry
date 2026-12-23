"""Command-line interface for VFX Audio Foundry."""
import argparse
import json
from pathlib import Path
import sys

from . import config, contracts, engines, generator, meter, server, sources


def _print_json(data):
    print(json.dumps(data, ensure_ascii=False, indent=2, allow_nan=False))


def cmd_serve(args):
    home = Path(args.home).expanduser().resolve() if args.home else config.default_home()
    source_dirs = [Path(p).expanduser().resolve() for p in args.library_dir] if args.library_dir else None
    with server.create_server(
        args.port,
        home=home,
        source_dirs=source_dirs,
        three_dir=args.three_dir,
        vfx_catalog_dir=args.vfx_catalog_dir,
        seed_demo_if_empty=not args.no_seed,
    ) as http:
        print(f"VFX Audio Foundry listening on http://127.0.0.1:{http.server_port}/", flush=True)
        print(f"Data directory: {http.arena.home}", flush=True)
        try:
            http.serve_forever()
        except KeyboardInterrupt:
            pass
    return 0


def cmd_seed_demo(args):
    home = Path(args.home).expanduser().resolve() if args.home else config.default_home()
    created = sources.ensure_starter_pack(home)
    idx = sources.AudioRAGIndex(home / "acoustic_index.json")
    rows = idx.scan(sources.default_roots(home))
    _print_json(dict(ok=True, home=str(home), starter_files=len(created), total_indexed=len(rows)))
    return 0


def cmd_scan(args):
    home = Path(args.home).expanduser().resolve() if args.home else config.default_home()
    idx = sources.AudioRAGIndex(home / "acoustic_index.json")
    roots = [Path(d).expanduser().resolve() for d in args.dirs] if args.dirs else None
    rows = idx.scan(roots, append=args.append)
    _print_json(dict(ok=True, index_path=str(idx.path), indexed=len(rows)))
    return 0


def cmd_detect(args):
    home = Path(args.home).expanduser().resolve() if args.home else config.default_home()
    _print_json(engines.detect_engines(home / "acoustic_index.json"))
    return 0


def cmd_inspect(args):
    keyframes = []
    if args.anticipation_ms is not None:
        keyframes.append(dict(kind="anticipation", t_ms=args.anticipation_ms))
    keyframes.append(dict(kind="impact_peak", t_ms=args.impact_ms))
    if args.fade_out_ms is not None:
        keyframes.append(dict(kind="fade_out", t_ms=args.fade_out_ms))
    tl = contracts.build_vfx_timeline(
        vfx_id=Path(args.wav).stem,
        keyframes=keyframes,
        duration_ms=args.duration_ms,
        runtime_profile=args.profile,
        category=args.category,
    )
    report = meter.inspect_audio(Path(args.wav), tl, final=args.final)
    if args.anticipation_ms and report["metrics"]["onset_ms"] is not None:
        delay = abs(report["metrics"]["onset_ms"] - args.anticipation_ms)
        adjusted = dict(report["metrics"], onset_ms=delay)
        format_ok = next((r["passed"] for r in report["hard_gate"]["rules"] if r["rule_id"] == "G1.format"), True)
        report["hard_gate"] = meter.hard_gate(adjusted, tl, format_ok=format_ok, final=args.final)
    _print_json(report)
    return 0 if report["hard_gate"]["passed"] else 1


def cmd_generate(args):
    home = Path(args.home).expanduser().resolve() if args.home else config.default_home()
    tl = contracts.build_vfx_timeline(
        vfx_id=args.vfx_id,
        description=args.description,
        keyframes=[
            dict(kind="anticipation", t_ms=args.anticipation_ms),
            dict(kind="impact_peak", t_ms=args.impact_ms),
            dict(kind="sustain_tail", t_ms=args.sustain_ms),
            dict(kind="fade_out", t_ms=args.fade_out_ms),
        ],
        duration_ms=args.duration_ms,
        max_safe_tail_ms=args.fade_out_ms,
        runtime_profile=args.profile,
        category=args.category,
    )
    source_dirs = [Path(p).expanduser().resolve() for p in args.library_dir] if args.library_dir else None
    batch = generator.run_generation_pipeline(
        tl,
        output_dir=args.out,
        seed=args.seed,
        index=home / "acoustic_index.json",
        source_dirs=source_dirs,
        online=not args.offline,
        commercial_only=args.commercial_only,
        engine=args.engine,
        cue_mode=args.cue_mode,
    )
    summary = dict(
        ok=True,
        output_dir=batch["output_dir"],
        candidates=len(batch["candidates"]),
        promoted=[
            dict(
                take_id=t["take_id"],
                pool=t["assigned_pool"],
                direction=t["direction"],
                total_score=round(t["total_score"], 2),
                lufs=round(t["metrics"]["lufs"], 2) if t["metrics"]["lufs"] is not None else None,
                true_peak_dbtp=round(t["metrics"]["true_peak_dbtp"], 2) if t["metrics"]["true_peak_dbtp"] is not None else None,
                usage_status=t["usage_status"],
                file_path=t["file_path"],
            )
            for t in batch["promoted"]
        ],
    )
    _print_json(summary)
    return 0


def build_parser():
    parser = argparse.ArgumentParser(
        prog="audio-foundry",
        description="VFX Audio Foundry — VFX-synchronized SFX compiler, BS.1770-5 QA engine & blind-listening arena.",
    )
    sub = parser.add_subparsers(dest="command", required=True)

    p_serve = sub.add_parser("serve", help="Start the loopback Audio Foundry web workbench")
    p_serve.add_argument("--port", type=int, default=config.DEFAULT_PORT, help="Loopback port (default: 8191)")
    p_serve.add_argument("--home", help="Data directory for SQLite state, caches, runs & anchors")
    p_serve.add_argument("--library-dir", action="append", help="Extra local audio directory (repeatable)")
    p_serve.add_argument("--three-dir", help="Optional local Three.js directory for 100%% offline 3D previews")
    p_serve.add_argument("--vfx-catalog-dir", help="Optional external VFX catalog directory (catalog.json)")
    p_serve.add_argument("--no-seed", action="store_true", help="Do not auto-generate the procedural starter audio pack")
    p_serve.set_defaults(func=cmd_serve)

    p_seed = sub.add_parser("seed-demo", help="Generate the 12-file CC0 procedural starter pack and index it")
    p_seed.add_argument("--home", help="Data directory")
    p_seed.set_defaults(func=cmd_seed_demo)

    p_scan = sub.add_parser("scan", help="Scan audio directories into the local acoustic RAG index")
    p_scan.add_argument("--home", help="Data directory")
    p_scan.add_argument("--append", action="store_true", help="Append to existing index instead of replacing")
    p_scan.add_argument("dirs", nargs="*", help="Audio directories to scan")
    p_scan.set_defaults(func=cmd_scan)

    p_detect = sub.add_parser("detect", help="Detect local audio engines, Apple AU, DAWs, and optional AI agents")
    p_detect.add_argument("--home", help="Data directory")
    p_detect.set_defaults(func=cmd_detect)

    p_inspect = sub.add_parser("inspect", help="Run ITU-R BS.1770-5 + 5-gate hard QA on a 48 kHz WAV file")
    p_inspect.add_argument("wav", help="Path to WAV file")
    p_inspect.add_argument("--profile", default=contracts.DEFAULT_PROFILE, choices=list(contracts.RUNTIME_PROFILES))
    p_inspect.add_argument("--category", default=None, help="Loudness category (e.g. light_cast, heavy_impact)")
    p_inspect.add_argument("--duration-ms", type=float, default=None)
    p_inspect.add_argument("--anticipation-ms", type=float, default=None)
    p_inspect.add_argument("--impact-ms", type=float, default=0.0)
    p_inspect.add_argument("--fade-out-ms", type=float, default=None)
    p_inspect.add_argument("--final", action="store_true", help="Use strict final tolerance (+/- 0.5 LU)")
    p_inspect.set_defaults(func=cmd_inspect)

    p_gen = sub.add_parser("generate", help="Run headless 30->10 stratified SFX compilation")
    p_gen.add_argument("--vfx-id", default="fireball")
    p_gen.add_argument("--description", required=True, help="Natural language sound description (CN/EN)")
    p_gen.add_argument("--profile", default=contracts.DEFAULT_PROFILE, choices=list(contracts.RUNTIME_PROFILES))
    p_gen.add_argument("--category", default="light_cast")
    p_gen.add_argument("--cue-mode", default="pair", choices=list(engines.MODES))
    p_gen.add_argument("--engine", default="freesound_cc0_dsp", choices=list(engines.ENGINES))
    p_gen.add_argument("--duration-ms", type=float, default=1350)
    p_gen.add_argument("--anticipation-ms", type=float, default=40)
    p_gen.add_argument("--impact-ms", type=float, default=650)
    p_gen.add_argument("--sustain-ms", type=float, default=860)
    p_gen.add_argument("--fade-out-ms", type=float, default=1120)
    p_gen.add_argument("--seed", type=int, default=0)
    p_gen.add_argument("--home", help="Data directory")
    p_gen.add_argument("--out", help="Output run directory")
    p_gen.add_argument("--library-dir", action="append", help="Extra local audio directory (repeatable)")
    p_gen.add_argument("--offline", action="store_true", help="Skip Freesound network search")
    p_gen.add_argument("--commercial-only", action="store_true", help="Restrict corpus to commercial_cleared sources")
    p_gen.set_defaults(func=cmd_generate)

    return parser


def main(argv=None):
    parser = build_parser()
    args = parser.parse_args(argv)
    return args.func(args)


if __name__ == "__main__":
    sys.exit(main())
