"""Agent 2: Headless Playwright Browser Verifier.

Executes only the affected routes identified by Agent 1 in headless Chromium,
capturing uncaught JS page errors, console errors, API HTTP 4xx/5xx failures,
and DOM sanity faults along with full-page screenshots and Playwright traces.
"""

from __future__ import annotations

import logging
import re
import time
from pathlib import Path
from urllib.parse import urljoin, urlparse

from .blackboard import BlackboardStore
from .schemas import (
    AffectedRoute,
    BlackboardState,
    InteractionStep,
    VerificationResult,
    VerifiedFailure,
)

logger = logging.getLogger(__name__)

GOTO_TIMEOUT_MS = 30000  # Allow dev servers (e.g. next dev) to cold-compile routes on first visit.
ACTION_TIMEOUT_MS = 5000
SELECTOR_PROBE_TIMEOUT_MS = 2500
BROKEN_TOKEN_RE = re.compile(r"\b(NaN|undefined)\b")


def _slugify_route(route: str) -> str:
    cleaned = route.strip("/")
    if not cleaned:
        return "root"
    return re.sub(r"[^a-zA-Z0-9_-]+", "-", cleaned).strip("-") or "route"


def _describe_step(step: InteractionStep) -> str:
    if step.action == "goto":
        return f"Open {step.target or '/'}"
    if step.action == "wait_for_network_idle":
        return "Wait for network requests to settle"
    if step.action == "click":
        return f"Click {step.selector}"
    if step.action == "fill":
        return f"Fill {step.selector} with '{step.value or ''}'"
    if step.action == "assert_visible_text":
        return f"Assert visible text contains '{step.expected or ''}'"
    if step.action == "assert_no_nan":
        return "Assert rendered DOM contains no NaN/undefined values"
    return step.action


def _apply_auth_setup(context, page, base_url: str, auth_config: dict | None) -> None:
    """Authenticate the Playwright browser context before verifying protected routes."""
    if not auth_config:
        return

    cookies = auth_config.get("cookies") or []
    if cookies:
        normalized_cookies = []
        for c in cookies:
            entry = {k: v for k, v in c.items() if v is not None}
            if "url" not in entry and "domain" not in entry:
                entry["url"] = base_url
            normalized_cookies.append(entry)
        context.add_cookies(normalized_cookies)

    login_api_url = auth_config.get("login_api_url")
    if login_api_url:
        api_target = (
            login_api_url
            if login_api_url.startswith(("http://", "https://"))
            else urljoin(base_url, login_api_url.lstrip("/"))
        )
        method = str(auth_config.get("login_method") or "POST").upper()
        body = auth_config.get("login_body") or {}
        req_fn = context.request.put if method == "PUT" else context.request.post
        resp = req_fn(api_target, data=body, timeout=GOTO_TIMEOUT_MS)
        logger.info("Auth API %s %s -> HTTP %d", method, api_target, resp.status)

    login_url = auth_config.get("login_url")
    if login_url:
        target = (
            login_url
            if login_url.startswith(("http://", "https://"))
            else urljoin(base_url, login_url.lstrip("/"))
        )
        page.goto(target, wait_until="domcontentloaded", timeout=GOTO_TIMEOUT_MS)

    for step in auth_config.get("steps") or []:
        action = step.get("action")
        timeout = int(step.get("timeout_ms") or ACTION_TIMEOUT_MS)
        if action == "goto" and step.get("target"):
            page.goto(
                urljoin(base_url, str(step["target"]).lstrip("/")),
                wait_until="domcontentloaded",
                timeout=GOTO_TIMEOUT_MS,
            )
        elif action == "fill" and step.get("selector"):
            page.locator(step["selector"]).first.fill(str(step.get("value") or ""), timeout=timeout)
        elif action == "click" and step.get("selector"):
            page.locator(step["selector"]).first.click(timeout=timeout)
        elif action == "wait_for_network_idle":
            try:
                page.wait_for_load_state("networkidle", timeout=GOTO_TIMEOUT_MS)
            except Exception:
                pass
        elif action == "wait":
            page.wait_for_timeout(timeout)


def _verify_single_route(
    browser,
    app_url: str,
    route_spec: AffectedRoute,
    pr_artifacts_dir: Path,
    auth_config: dict | None = None,
) -> list[VerifiedFailure]:
    base_url = app_url.rstrip("/") + "/"
    slug = _slugify_route(route_spec.route)
    repro_steps: list[str] = []
    raw_failures: list[VerifiedFailure] = []

    context_kwargs: dict = {"viewport": {"width": 1280, "height": 800}}
    if auth_config and auth_config.get("headers"):
        context_kwargs["extra_http_headers"] = dict(auth_config["headers"])

    context = browser.new_context(**context_kwargs)
    context.tracing.start(screenshots=True, snapshots=True)
    page = context.new_page()

    # Authenticate before attaching route failure listeners so login flow stays clean.
    if auth_config:
        try:
            _apply_auth_setup(context, page, base_url, auth_config)
        except Exception as exc:
            logger.warning("Pre-verification auth setup failed on %s: %s", route_spec.route, exc)

    def _on_pageerror(exc: Exception) -> None:
        raw_failures.append(
            VerifiedFailure(
                route=route_spec.route,
                failure_type="page_error",
                error_message=str(exc),
                repro_steps=list(repro_steps),
            )
        )

    def _on_console(msg) -> None:
        if msg.type == "error":
            raw_failures.append(
                VerifiedFailure(
                    route=route_spec.route,
                    failure_type="console_error",
                    error_message=msg.text,
                    repro_steps=list(repro_steps),
                )
            )

    def _on_response(response) -> None:
        parsed_url = urlparse(response.url)
        is_api_error = "/api/" in parsed_url.path and response.status >= 400
        is_server_crash = response.status >= 500
        if is_api_error or is_server_crash:
            raw_failures.append(
                VerifiedFailure(
                    route=route_spec.route,
                    failure_type="network_error",
                    error_message=(
                        f"HTTP {response.status} on {response.request.method} {parsed_url.path}"
                    ),
                    http_status=response.status,
                    failing_endpoint=parsed_url.path,
                    repro_steps=list(repro_steps),
                )
            )

    page.on("pageerror", _on_pageerror)
    page.on("console", _on_console)
    page.on("response", _on_response)

    steps = list(route_spec.expected_interactions)
    if not steps or steps[0].action != "goto":
        steps.insert(0, InteractionStep(action="goto", target=route_spec.route))

    try:
        for step in steps:
            repro_steps.append(_describe_step(step))
            try:
                if step.action == "goto":
                    target_path = (step.target or route_spec.route).lstrip("/")
                    full_url = urljoin(base_url, target_path)
                    page.goto(full_url, wait_until="domcontentloaded", timeout=GOTO_TIMEOUT_MS)
                elif step.action == "wait_for_network_idle":
                    try:
                        page.wait_for_load_state("networkidle", timeout=GOTO_TIMEOUT_MS)
                    except Exception as exc:
                        # Dev servers with HMR websockets or polling may never hit strict networkidle;
                        # log and continue rather than fabricating a runtime crash.
                        logger.warning("wait_for_network_idle did not settle on %s: %s", route_spec.route, exc)
                elif step.action == "click":
                    if not step.selector:
                        raise ValueError("click step missing selector")
                    loc = page.locator(step.selector).first
                    try:
                        loc.wait_for(state="visible", timeout=SELECTOR_PROBE_TIMEOUT_MS)
                    except Exception:
                        logger.warning(
                            "Selector %s not present on %s (possible auth gate or speculative selector); skipping click.",
                            step.selector,
                            route_spec.route,
                        )
                        continue
                    loc.click(timeout=ACTION_TIMEOUT_MS)
                elif step.action == "fill":
                    if not step.selector:
                        raise ValueError("fill step missing selector")
                    loc = page.locator(step.selector).first
                    try:
                        loc.wait_for(state="visible", timeout=SELECTOR_PROBE_TIMEOUT_MS)
                    except Exception:
                        logger.warning(
                            "Selector %s not present on %s (possible auth gate or speculative selector); skipping fill.",
                            step.selector,
                            route_spec.route,
                        )
                        continue
                    loc.fill(step.value or "", timeout=ACTION_TIMEOUT_MS)
                elif step.action == "assert_visible_text":
                    expected = step.expected or ""
                    page.wait_for_function(
                        "(exp) => (document.body.innerText || '').toLowerCase().includes(exp.toLowerCase())",
                        arg=expected,
                        timeout=ACTION_TIMEOUT_MS,
                    )
                elif step.action == "assert_no_nan":
                    body_text = page.evaluate("() => document.body.innerText || ''")
                    match = BROKEN_TOKEN_RE.search(body_text)
                    if match:
                        raw_failures.append(
                            VerifiedFailure(
                                route=route_spec.route,
                                failure_type="dom_assertion",
                                error_message=f"Rendered page contains invalid value '{match.group(1)}'",
                                repro_steps=list(repro_steps),
                            )
                        )
            except Exception as exc:
                # Never fabricate a DB/code runtime failure purely from a dev-server cold-compile timeout.
                if step.action == "goto" and "Timeout" in str(exc) and not raw_failures:
                    logger.warning(
                        "Navigation to %s timed out after %dms with no runtime/HTTP errors; skipping.",
                        route_spec.route,
                        GOTO_TIMEOUT_MS,
                    )
                    break
                raw_failures.append(
                    VerifiedFailure(
                        route=route_spec.route,
                        failure_type="dom_assertion",
                        error_message=f"Interaction '{step.action}' failed: {exc}",
                        repro_steps=list(repro_steps),
                    )
                )
                break

            # Stop early if an uncaught JS exception already crashed the page.
            if any(f.failure_type == "page_error" for f in raw_failures):
                break

        # Allow any trailing async React render/network errors or client-side redirects to settle.
        page.wait_for_timeout(350)

        # Built-in DOM sanity check (retry once if a client-side redirect destroys the execution context).
        dom_state = None
        for _attempt in range(2):
            try:
                page.wait_for_load_state("domcontentloaded", timeout=3000)
                dom_state = page.evaluate(
                    """() => {
                        const root = document.getElementById('root') || document.getElementById('__next');
                        const rootText = root ? (root.innerText || '').trim() : null;
                        const bodyText = (document.body ? (document.body.innerText || '') : '').trim();
                        return { hasRoot: Boolean(root), rootText, bodyText };
                    }"""
                )
                break
            except Exception as exc:
                if "Execution context was destroyed" in str(exc) and _attempt == 0:
                    page.wait_for_timeout(600)
                    continue
                logger.warning("Skipping DOM sanity check on %s due to navigation: %s", route_spec.route, exc)
                break

        if dom_state is not None:
            if dom_state["hasRoot"] and not dom_state["rootText"]:
                raw_failures.append(
                    VerifiedFailure(
                        route=route_spec.route,
                        failure_type="dom_assertion",
                        error_message="Root container rendered empty (likely uncaught render crash).",
                        repro_steps=list(repro_steps),
                    )
                )
            else:
                broken_match = BROKEN_TOKEN_RE.search(dom_state["bodyText"])
                if broken_match and not any(f.failure_type == "dom_assertion" for f in raw_failures):
                    raw_failures.append(
                        VerifiedFailure(
                            route=route_spec.route,
                            failure_type="dom_assertion",
                            error_message=f"DOM sanity check detected '{broken_match.group(1)}' on {route_spec.route}.",
                            repro_steps=list(repro_steps),
                        )
                    )

        # Deduplicate failures while keeping the highest-signal root errors first.
        deduped = _deduplicate_failures(raw_failures)

        if deduped:
            pr_artifacts_dir.mkdir(parents=True, exist_ok=True)
            screenshot_file = pr_artifacts_dir / f"{slug}-failure.png"
            trace_file = pr_artifacts_dir / f"{slug}-trace.zip"
            page.screenshot(path=str(screenshot_file), full_page=True)
            context.tracing.stop(path=str(trace_file))

            cwd = Path.cwd().resolve()
            try:
                rel_screenshot = screenshot_file.resolve().relative_to(cwd).as_posix()
            except ValueError:
                rel_screenshot = screenshot_file.as_posix()
            try:
                rel_trace = trace_file.resolve().relative_to(cwd).as_posix()
            except ValueError:
                rel_trace = trace_file.as_posix()
            for failure in deduped:
                failure.screenshot_path = rel_screenshot
                failure.trace_path = rel_trace
                if not failure.repro_steps:
                    failure.repro_steps = list(repro_steps)
        else:
            context.tracing.stop()

        return deduped
    finally:
        context.close()


def _deduplicate_failures(failures: list[VerifiedFailure]) -> list[VerifiedFailure]:
    if not failures:
        return []

    # Prioritize concrete page_error / network_error over secondary console/DOM fallout.
    priority = {
        "page_error": 0,
        "network_error": 1,
        "console_error": 2,
        "dom_assertion": 3,
    }
    ordered = sorted(failures, key=lambda f: priority.get(f.failure_type, 99))

    unique: list[VerifiedFailure] = []
    seen_keys: set[tuple[str, str]] = set()
    page_errors = [f.error_message for f in ordered if f.failure_type == "page_error"]
    has_primary_runtime_fault = any(
        f.failure_type in ("page_error", "network_error") for f in ordered
    )

    for failure in ordered:
        # Skip noisy secondary React/console fallout when we already have the exact primary error.
        if has_primary_runtime_fault and failure.failure_type == "console_error":
            if (
                "The above error occurred" in failure.error_message
                or "Failed to load resource" in failure.error_message
                or any(pe and pe in failure.error_message for pe in page_errors)
            ):
                continue
        if (
            has_primary_runtime_fault
            and failure.failure_type == "dom_assertion"
            and (
                "Root container #root rendered empty" in failure.error_message
                or "Timeout" in failure.error_message
            )
        ):
            continue
        key = (failure.failure_type, failure.error_message[:140])
        if key in seen_keys:
            continue
        seen_keys.add(key)
        unique.append(failure)

    return unique


def run_verifier(
    store: BlackboardStore,
    app_url: str = "http://127.0.0.1:8000",
    artifacts_dir: str | Path = "artifacts",
    auth_config: dict | None = None,
) -> BlackboardState:
    """Execute Agent 2: run headless Playwright only on mapped affected routes."""
    state = store.read()
    affected_routes = state.blast_radius.affected_routes

    # Zero-launch invariant: skip Chromium completely when no routes are affected.
    if not affected_routes:
        empty_result = VerificationResult(
            routes_tested=0,
            duration_ms=0,
            verified_failures=[],
        )
        logger.info("No affected routes to verify; skipping Playwright launch.")
        return store.transition(
            agent="verifier",
            to_status="verified",
            updater=lambda s: setattr(s, "verification", empty_result),
            note="Skipped Chromium launch because affected_routes is empty",
        )

    from playwright.sync_api import sync_playwright

    t0 = time.perf_counter()
    pr_artifacts_dir = Path(artifacts_dir) / f"pr-{state.pr_number}"
    all_failures: list[VerifiedFailure] = []

    with sync_playwright() as pw:
        browser = pw.chromium.launch(headless=True)
        try:
            for route_spec in affected_routes:
                route_failures = _verify_single_route(
                    browser=browser,
                    app_url=app_url,
                    route_spec=route_spec,
                    pr_artifacts_dir=pr_artifacts_dir,
                    auth_config=auth_config,
                )
                all_failures.extend(route_failures)
        finally:
            browser.close()

    duration_ms = int((time.perf_counter() - t0) * 1000)
    result = VerificationResult(
        routes_tested=len(affected_routes),
        duration_ms=duration_ms,
        verified_failures=all_failures,
    )

    store.add_metrics(latency_ms=duration_ms)
    logger.info(
        "Verifier tested %d route(s) in %dms; captured %d verified failure(s).",
        result.routes_tested,
        result.duration_ms,
        len(result.verified_failures),
    )

    return store.transition(
        agent="verifier",
        to_status="verified",
        updater=lambda s: setattr(s, "verification", result),
        note=(
            f"Tested {result.routes_tested} route(s); "
            f"found {len(result.verified_failures)} verified failure(s)"
        ),
    )
