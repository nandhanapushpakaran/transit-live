"""Browser experiments for scenarios A–D, run in a real browser via Playwright.

  A  Normal        live stream in the browser: frames, latency, markers on map
  B  Offline       (B1) reload with no network: app shell, map, last positions, timetable
                   (B2) offline event injector: cut and restore the network N times,
                        measure detection time and reconnection time
                   (B3) silent stall: socket open but no data; tests the client watchdog
  C  Install       Chrome's own installability check (DevTools protocol) + manifest
  D  Cross-device  phone / tablet / desktop emulation: layout, markers, screenshots

Setup (once):  pip install playwright && python -m playwright install chromium
Start server:  uvicorn app.main:app --port 8000
Run:           python experiments/pwa_audit.py
"""

from __future__ import annotations

import argparse
import asyncio
import json
import statistics
import time
from pathlib import Path

from playwright.async_api import Browser, async_playwright

RESULTS = Path(__file__).resolve().parent.parent / "results"
SHOTS = RESULTS / "screenshots"

# Stage 1 of the research design: success thresholds the prototype must meet.
THRESHOLDS = {
    "A_latency_p95_ms": 500,          # browser end-to-end latency, 95th percentile
    "A_delivery_ratio_min": 0.95,     # share of expected updates (1 per tick) rendered
    "B_offline_shell_load": True,     # app opens with no network after first visit
    "B_detect_offline_max_ms": 2000,  # UI shows offline state within 2 s
    "B_reconnect_max_ms": 5000,       # live again within 5 s of network returning
    "B_detect_stall_max_ms": 10000,   # silent stall noticed by the watchdog within 10 s (watchdog 8 s)
    "E_kb_per_client_min_max": 200,   # data use of one open client, KB per minute (checked in latency_benchmark.py)
    "C_installability_errors": 0,
    "D_devices_pass_ratio": 1.0,
}

DEVICES = ["Desktop Chrome", "Pixel 7", "iPhone 14", "Galaxy Tab S4"]


def stats_of(values):
    v = sorted(values)
    if not v:
        return {"n": 0}
    q = lambda p: v[min(len(v) - 1, int(p * len(v)))]
    return {"n": len(v), "mean": round(statistics.fmean(v), 1), "p50": round(q(0.5), 1),
            "p95": round(q(0.95), 1), "max": round(v[-1], 1)}


STOP = {}


async def wait_live(page, timeout=15000):
    await page.wait_for_function("window.__pwaStats && window.__pwaStats.mode === 'live' "
                                 "&& document.querySelectorAll('.bus-marker').length > 0", timeout=timeout)


async def scenario_a(browser: Browser, url: str, seconds: int) -> tuple[dict, object, object]:
    ctx = await browser.new_context(viewport={"width": 1280, "height": 800})
    page = await ctx.new_page()
    await page.goto(url)
    await page.wait_for_function("typeof stopsById !== 'undefined' && Object.keys(stopsById).length > 0", timeout=15000)
    # a busy real stop: the one served by the most lines
    STOP["id"] = await page.evaluate("""async () => {
        const c = Object.values(stopsById).sort((a, b) => b.routes.length - a.routes.length).slice(0, 15);
        for (const s of c) {   // skip stops where lines only end (depots, termini): no departures to show
            const t = await (await fetch(`/api/stops/${s.id}/timetable`)).json();
            if (t.lines.length) return s.id;
        }
        return c[0].id;
    }""")
    health = await page.evaluate("fetch('/api/health').then(r => r.json())")
    STOP["tick"] = health["tick_s"]
    await page.wait_for_function("navigator.serviceWorker.controller !== null", timeout=15000)
    await wait_live(page)
    start = await page.evaluate("window.__pwaStats.frames")
    await page.wait_for_timeout(seconds * 1000)
    s = await page.evaluate("window.__pwaStats")
    frames = s["frames"] - start
    vehicles = await page.evaluate("fetch('/api/health').then(r => r.json()).then(j => j.vehicles)")
    markers = await page.evaluate("document.querySelectorAll('.bus-marker').length")
    await page.evaluate("openStop('%s')" % STOP['id'] + "")
    await page.wait_for_function("!document.querySelector('#arrivals li')?.textContent.includes('Loading')")
    await page.screenshot(path=SHOTS / "A_normal_desktop.png")
    await page.evaluate("document.querySelector('#sheet-close').click()")
    lat = stats_of(s["latency"][-frames:] if frames else [])
    result = {
        "seconds": seconds,
        "frames_rendered": frames,
        "tick_s": STOP["tick"],
        "delivery_ratio": round(min(1.0, frames / (seconds / STOP["tick"])), 3),
        "browser_latency_ms": lat,
        "ws_rtt_ms": stats_of(s["rtt"]),
        "markers_on_map": markers,
        "vehicles_on_server": vehicles,
        "service_worker_controlling": True,
    }
    result["pass"] = (lat.get("p95", 1e9) <= THRESHOLDS["A_latency_p95_ms"]
                      and result["delivery_ratio"] >= THRESHOLDS["A_delivery_ratio_min"]
                      and abs(markers - vehicles) <= 3)
    return result, ctx, page


async def scenario_c(ctx, page) -> dict:
    cdp = await ctx.new_cdp_session(page)
    errors = (await cdp.send("Page.getInstallabilityErrors"))["installabilityErrors"]
    manifest = await cdp.send("Page.getAppManifest")
    m = json.loads(manifest.get("data") or "{}")
    result = {
        "installability_errors": errors,
        "manifest_errors": manifest.get("errors", []),
        "manifest_url": manifest.get("url"),
        "name": m.get("name"), "display": m.get("display"), "start_url": m.get("start_url"),
        "icons": [f'{i.get("sizes")} {i.get("purpose", "any")}' for i in m.get("icons", [])],
        "beforeinstallprompt_fired": await page.evaluate("window.__pwaStats.installPromptAvailable"),
    }
    result["pass"] = len(errors) == THRESHOLDS["C_installability_errors"]
    await cdp.detach()
    return result


async def scenario_b(ctx, page, cycles: int) -> dict:
    # B1: cold reload with no network at all.
    await ctx.set_offline(True)
    t0 = time.perf_counter()
    await page.reload(wait_until="load")
    load_ms = (time.perf_counter() - t0) * 1000
    # 'offline' when the OS reports no network; 'reconnecting' when it reports a network
    # that does not work (e.g. captive portal). Both must leave the app usable.
    await page.wait_for_function("window.__pwaStats && ['offline', 'reconnecting'].includes(window.__pwaStats.mode)",
                                 timeout=10000)
    await page.wait_for_timeout(500)
    b1 = await page.evaluate("""() => ({
        title: document.title,
        ui_mode: window.__pwaStats.mode,
        routes_drawn: Object.keys(routeLayers).length,
        stops_drawn: Object.keys(stopsById).length,
        bus_markers: document.querySelectorAll('.bus-marker').length,
        restored_last_positions: window.__pwaStats.restoredFromCache,
        stale_style_applied: document.body.classList.contains('stale'),
        banner: document.querySelector('#banner').hidden ? null : document.querySelector('#banner').textContent,
        network_source: window.__pwaStats.networkSource,
        timetable_source: window.__pwaStats.timetableSource,
    })""")
    await page.evaluate("openStop('%s')" % STOP["id"])
    await page.wait_for_function("!document.querySelector('#timetable li')?.textContent.includes('Loading')", timeout=8000)
    b1["timetable_rows"] = await page.evaluate(
        "[...document.querySelectorAll('#timetable li')].filter(li => !li.classList.contains('empty')).length")
    b1["timetable_example"] = await page.evaluate("document.querySelector('#timetable li')?.textContent")
    await page.screenshot(path=SHOTS / "B_offline_reload.png")
    b1["sw_cache_stats"] = await page.evaluate("window.__getSwStats()")
    b1["reload_ms"] = round(load_ms)
    b1["pass"] = (b1["title"].startswith("Transit Live") and b1["routes_drawn"] >= 3 and b1["bus_markers"] > 0
                  and b1["timetable_rows"] > 0 and b1["network_source"] == "cache")

    # B2: offline event injector on a live session.
    await ctx.set_offline(False)
    await page.reload()
    await wait_live(page)
    detect, recover = [], []
    for _ in range(cycles):
        await page.wait_for_timeout(2000)
        t = time.perf_counter()
        await ctx.set_offline(True)
        await page.wait_for_function("window.__pwaStats.mode !== 'live'", timeout=15000)
        detect.append((time.perf_counter() - t) * 1000)
        await page.wait_for_timeout(3000)
        if _ == 0:
            await page.screenshot(path=SHOTS / "B_offline_during_session.png")
        t = time.perf_counter()
        await ctx.set_offline(False)
        await page.wait_for_function("window.__pwaStats.mode === 'live'", timeout=30000)
        recover.append((time.perf_counter() - t) * 1000)
    b2 = {"cycles": cycles, "detect_offline_ms": stats_of(detect), "reconnect_ms": stats_of(recover),
          "raw_detect_ms": [round(x) for x in detect], "raw_reconnect_ms": [round(x) for x in recover]}
    b2["pass"] = (max(detect) <= THRESHOLDS["B_detect_offline_max_ms"]
                  and max(recover) <= THRESHOLDS["B_reconnect_max_ms"])

    # B3: silent stall. The socket stays open but data stops (typical on mobile:
    # tunnel, weak signal). No 'offline' event fires, so only the client watchdog can notice.
    stall = {"on": False}

    def route_ws(ws):
        server = ws.connect_to_server()
        server.on_message(lambda m: None if stall["on"] else ws.send(m))

    page3 = await ctx.new_page()
    await page3.route_web_socket("**/ws", route_ws)
    await page3.goto(page.url)
    await wait_live(page3)
    await page3.wait_for_timeout(2000)
    t = time.perf_counter()
    stall["on"] = True
    await page3.wait_for_function("window.__pwaStats.mode !== 'live'", timeout=20000)
    detect3 = (time.perf_counter() - t) * 1000
    await page3.screenshot(path=SHOTS / "B_silent_stall.png")
    stall["on"] = False
    t = time.perf_counter()
    await page3.wait_for_function("window.__pwaStats.mode === 'live'", timeout=30000)
    recover3 = (time.perf_counter() - t) * 1000
    await page3.close()
    b3 = {"detect_stall_ms": round(detect3), "recover_ms": round(recover3)}
    b3["pass"] = detect3 <= THRESHOLDS["B_detect_stall_max_ms"] and recover3 <= THRESHOLDS["B_reconnect_max_ms"]
    return {"B1_offline_reload": b1, "B2_offline_injector": b2, "B3_silent_stall": b3,
            "pass": b1["pass"] and b2["pass"] and b3["pass"]}


async def scenario_d(pw, url: str) -> dict:
    out = {}
    browsers = {"chromium": pw.chromium, "firefox": pw.firefox, "webkit": pw.webkit}
    for engine_name, engine in browsers.items():
        try:
            browser = await engine.launch()
        except Exception as e:  # engine not installed
            out[engine_name] = {"skipped": str(e).splitlines()[0][:120]}
            continue
        for name in DEVICES:
            desc = dict(pw.devices[name])
            if engine_name == "firefox":
                desc.pop("is_mobile", None)
                desc.pop("has_touch", None)
            ctx = await browser.new_context(**{k: v for k, v in desc.items() if k != "default_browser_type"})
            page = await ctx.new_page()
            r = {"engine": engine_name}
            try:
                await page.goto(url)
                await wait_live(page)
                await page.evaluate("openStop('%s')" % STOP["id"])
                await page.wait_for_timeout(1200)
                r.update(await page.evaluate("""() => {
                    const map = document.querySelector('#map').getBoundingClientRect();
                    const sheet = document.querySelector('#sheet').getBoundingClientRect();
                    return {
                      viewport: `${innerWidth}x${innerHeight}`,
                      horizontal_overflow: document.documentElement.scrollWidth > innerWidth,
                      map_height_ratio: +(map.height / innerHeight).toFixed(2),
                      sheet_within_viewport: sheet.right <= innerWidth + 1 && sheet.bottom <= innerHeight + 1,
                      bus_markers: document.querySelectorAll('.bus-marker').length,
                      service_worker: 'serviceWorker' in navigator,
                      ios_install_hint_shown: !document.querySelector('#ios-hint').hidden,
                    };
                }"""))
                shot = SHOTS / f"D_{engine_name}_{name.replace(' ', '_')}.png"
                await page.screenshot(path=shot)
                r["screenshot"] = shot.name
                r["pass"] = (not r["horizontal_overflow"] and r["map_height_ratio"] >= 0.6
                             and r["sheet_within_viewport"] and r["bus_markers"] > 0)
            except Exception as e:
                r.update({"pass": False, "error": str(e)[:200]})
            out.setdefault(engine_name, {})[name] = r
            await ctx.close()
        await browser.close()
    runs = [r for eng in out.values() for r in eng.values() if isinstance(r, dict) and "pass" in r]
    ratio = sum(r["pass"] for r in runs) / len(runs) if runs else 0
    return {"devices": out, "pass_ratio": round(ratio, 3), "pass": ratio >= THRESHOLDS["D_devices_pass_ratio"]}


async def main(args):
    SHOTS.mkdir(parents=True, exist_ok=True)
    report = {"url": args.url, "generated": time.strftime("%Y-%m-%d %H:%M:%S"), "thresholds": THRESHOLDS}
    async with async_playwright() as pw:
        browser = await pw.chromium.launch()
        report["browser"] = f"chromium {browser.version}"
        print("Scenario A: normal live session ...", flush=True)
        report["A_normal"], ctx, page = await scenario_a(browser, args.url, args.seconds)
        print("Scenario C: installability ...", flush=True)
        report["C_install"] = await scenario_c(ctx, page)
        print("Scenario B: offline ...", flush=True)
        report["B_offline"] = await scenario_b(ctx, page, args.cycles)
        await ctx.close()
        await browser.close()
        print("Scenario D: cross-device ...", flush=True)
        report["D_cross_device"] = await scenario_d(pw, args.url)

    verdict = {k: report[k]["pass"] for k in ("A_normal", "B_offline", "C_install", "D_cross_device")}
    report["verdict"] = verdict
    report["hypothesis_supported"] = all(verdict.values())
    (RESULTS / "audit_report.json").write_text(json.dumps(report, indent=2, ensure_ascii=False))

    A, B1, B2, C = report["A_normal"], report["B_offline"]["B1_offline_reload"], \
        report["B_offline"]["B2_offline_injector"], report["C_install"]
    B3 = report["B_offline"]["B3_silent_stall"]
    ok = lambda b: "PASS" if b else "FAIL"
    md = [
        f"# PWA audit — {report['generated']} ({report['browser']})", "",
        "| Scenario | Measure | Result | Threshold | Verdict |", "|---|---|---|---|---|",
        f"| A Normal | Browser latency p95 | {A['browser_latency_ms'].get('p95')} ms | ≤ {THRESHOLDS['A_latency_p95_ms']} ms | {ok(A['pass'])} |",
        f"| A Normal | Frames rendered / expected | {A['delivery_ratio']} | ≥ {THRESHOLDS['A_delivery_ratio_min']} | |",
        f"| A Normal | Buses on map / on server | {A['markers_on_map']} / {A['vehicles_on_server']} | equal | |",
        f"| B Offline | Reload with no network | shell from cache, {B1['routes_drawn']} lines, {B1['stops_drawn']} stops, {B1['bus_markers']} last-known buses, {B1['timetable_rows']} timetable rows | app usable | {ok(B1['pass'])} |",
        f"| B Offline | Time to show offline state (max of {B2['cycles']}) | {B2['detect_offline_ms'].get('max')} ms | ≤ {THRESHOLDS['B_detect_offline_max_ms']} ms | {ok(B2['pass'])} |",
        f"| B Offline | Time to be live again (max of {B2['cycles']}) | {B2['reconnect_ms'].get('max')} ms | ≤ {THRESHOLDS['B_reconnect_max_ms']} ms | |",
        f"| B Offline | Silent stall (no offline event): detected / live again | {B3['detect_stall_ms']} ms / {B3['recover_ms']} ms | ≤ {THRESHOLDS['B_detect_stall_max_ms']} ms / ≤ {THRESHOLDS['B_reconnect_max_ms']} ms | {ok(B3['pass'])} |",
        f"| C Install | Chrome installability errors | {len(C['installability_errors'])} | 0 | {ok(C['pass'])} |",
        f"| D Cross-device | Device/engine runs passing | {report['D_cross_device']['pass_ratio']:.0%} | 100% | {ok(report['D_cross_device']['pass'])} |",
        "", f"**Hypothesis supported:** {report['hypothesis_supported']}",
    ]
    (RESULTS / "audit_summary.md").write_text("\n".join(md) + "\n")
    print("\n".join(md))


if __name__ == "__main__":
    p = argparse.ArgumentParser()
    p.add_argument("--url", default="http://localhost:8000")
    p.add_argument("--seconds", type=int, default=30, help="duration of scenario A")
    p.add_argument("--cycles", type=int, default=5, help="offline/online cycles in scenario B2")
    asyncio.run(main(p.parse_args()))
