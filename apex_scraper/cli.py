"""
Command-line entry point: argument parsing, interactive prompt fallback,
and the diff-only standalone mode.
"""
import argparse
import asyncio
import json
import logging
import sys
from datetime import datetime, timezone
from pathlib import Path

from .netutils import normalize, compute_diff
from .scraper import ApexScraper

log = logging.getLogger("APEX")
logging.basicConfig(level=logging.INFO, format="[%(asctime)s] [%(levelname)s] %(message)s", datefmt="%H:%M:%S")


def ask(prompt, default=""):
    raw = input(f"{prompt} [{default}]: ").strip() if default else input(f"{prompt}: ").strip()
    return raw or default


def build_parser():
    p = argparse.ArgumentParser(description="APEX Lab Scraper - authorized-lab recon crawler")
    p.add_argument("url", nargs="?", help="Target URL (omit for interactive mode)")
    p.add_argument("-g", "--goals", default="emails titles",
                   help="Space/comma separated: emails titles links forms css fingerprint comments jsintel all")
    p.add_argument("--css", default="", help="CSS selector for the 'css' goal")
    p.add_argument("--depth", type=int, default=2)
    p.add_argument("--concurrency", type=int, default=3)
    p.add_argument("--delay", type=float, default=0.6)
    p.add_argument("--max-visited", type=int, default=1500)
    p.add_argument("--subdomains", action="store_true", help="Allow crawling into subdomains of the root")
    p.add_argument("--drop-query", action="store_true", help="Strip query strings when normalizing URLs")
    p.add_argument("--render-js", action="store_true", help="Enable Playwright fallback for near-empty (SPA) pages")
    p.add_argument("--resume", action="store_true", help="Resume from a prior state file for this target")
    p.add_argument("--state-file", default=None, help="Override the resume state file path")
    p.add_argument("--diff-against", default=None, help="After crawling, diff results against this prior results JSON")
    p.add_argument("--diff-only", nargs=2, metavar=("OLD_JSON", "NEW_JSON"),
                   help="Skip crawling; just diff two existing results files")
    p.add_argument("--external-recon", action="store_true",
                   help="Passive enrichment via crt.sh + Wayback CDX to find extra subdomains/orphaned URLs")
    p.add_argument("--stealth", action="store_true",
                   help="Bundle: realistic rotating-session UA, wider jitter, referer spoofing, "
                        "adaptive backoff on 403/429. Also caps --concurrency at 2 unless overridden.")
    p.add_argument("--user-agent", default=None, help="Override the User-Agent explicitly (implies realistic headers)")
    p.add_argument("--fake-referer", action="store_true",
                   help="Send a Google referer on the first request instead of none (implied by --stealth)")
    p.add_argument("--yes", action="store_true", help="Skip the interactive authorization confirmation prompt")
    return p


def run_diff_only(old_path, new_path):
    old_results = json.loads(Path(old_path).read_text(encoding="utf-8"))
    new_results = json.loads(Path(new_path).read_text(encoding="utf-8"))
    diff = compute_diff(old_results, new_results)
    stamp = datetime.now(timezone.utc).strftime("%Y%m%d_%H%M%S")
    out_path = Path.cwd() / f"apex_diff_{stamp}.json"
    out_path.write_text(json.dumps(diff, indent=2, ensure_ascii=False), encoding="utf-8")
    print(json.dumps(diff, indent=2))
    log.info("Wrote %s", out_path)


def main():
    parser = build_parser()
    args = parser.parse_args()

    if args.diff_only:
        run_diff_only(*args.diff_only)
        return

    print("APEX scraper — only crawl sites you are allowed to access.")

    if args.url:
        start = args.url
        goals_raw = args.goals
        css = args.css
        depth = args.depth
        conc = args.concurrency
        delay = args.delay
    else:
        start = ask("Website URL")
        print("Extract options: emails titles links forms css fingerprint comments jsintel all")
        goals_raw = ask("What to scrape", "emails titles")
        depth = int(ask("Max depth", "2"))
        conc = int(ask("Concurrency", "3"))
        delay = float(ask("Delay seconds", "0.6"))
        goals_preview = {g.lower() for g in goals_raw.replace(",", " ").split() if g}
        css = ask("CSS selector (optional)") if "css" in goals_preview or "all" in goals_preview else ""

    if not normalize(start):
        sys.exit("Need a valid http(s) URL")

    if not args.yes:
        confirm = ask(f"Confirm you are authorized to crawl {start} (yes/no)", "no")
        if confirm.lower() not in {"y", "yes"}:
            sys.exit("Authorization not confirmed. Aborting.")

    goals = {g.lower() for g in goals_raw.replace(",", " ").split() if g}

    if args.stealth and conc > 2:
        log.warning("--stealth caps concurrency at 2 (was %d) — high concurrency defeats single-session stealth", conc)
        conc = 2

    scraper = ApexScraper(
        start, goals,
        max_depth=depth, concurrency=conc, delay=delay,
        max_visited=args.max_visited,
        keep_query=not args.drop_query,
        subdomains=args.subdomains,
        css_selector=css,
        render_js=args.render_js,
        resume=args.resume,
        state_file=args.state_file,
        external_recon=args.external_recon,
        stealth=args.stealth,
        user_agent=args.user_agent,
        fake_referer=args.fake_referer,
    )
    try:
        if scraper.stealth or args.user_agent:
            log.info("Using User-Agent: %s", scraper.user_agent)
        asyncio.run(scraper.run())
    except KeyboardInterrupt:
        # Fallback for environments where the in-loop SIGINT handler didn't
        # get a chance to run (e.g. a second Ctrl-C, or a very early interrupt).
        print("Stopped by user — saving partial state...")
        scraper.save_state()
        scraper.save()

    if args.diff_against:
        scraper.save_diff(args.diff_against)


if __name__ == "__main__":
    main()
