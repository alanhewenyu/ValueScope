# Copyright (c) 2025-2026 Alan He. Licensed under AGPL-3.0. See LICENSE.
"""ValueScope FastAPI Backend — wraps existing modeling engine as REST API."""

import os
import sys
import threading

# Add project root to path so `modeling` package is importable
sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

import logging
logging.basicConfig(
    level=logging.INFO,
    format="%(asctime)s %(levelname)s [%(name)s] %(message)s",
    datefmt="%Y-%m-%d %H:%M:%S",
)
logger = logging.getLogger("valuescope")

# Must run before akshare/yfinance are imported or used: without it their
# timeout-less requests calls can hang forever and permanently occupy the
# cold-fetch gate in routers/stock.py. See backend/http_timeout.py.
from backend.http_timeout import install as _install_http_timeout
_install_http_timeout()

# Load .env file so SERPER_API_KEY, DEEPSEEK_API_KEY etc. are available
try:
    from dotenv import load_dotenv
    load_dotenv(os.path.join(os.path.dirname(os.path.abspath(__file__)), ".env"))
except ImportError:
    pass  # python-dotenv not installed; rely on real env vars

# Pre-initialize mini_racer V8 engine on main thread to avoid crash
# when akshare triggers it from a request handler thread.
# See: https://github.com/niceto-dev/mini_racer/issues/
try:
    import py_mini_racer
    _ctx = py_mini_racer.MiniRacer()
    _ctx.eval("1+1")  # Force V8 init
    del _ctx
except Exception:
    pass

import anyio
import anyio.to_thread
from fastapi import FastAPI, Request
from fastapi.middleware.cors import CORSMiddleware
from fastapi.middleware.gzip import GZipMiddleware
import time as _time

from backend import cache, data_cache
from backend.routers import stock, valuation, relative, portfolio, history, auth, admin

# Gunicorn replaces the worker every ~2,000 requests, even if they were
# just health checks. Let Railway pay for optional providers on first use.
_railway = bool(os.getenv("RAILWAY_ENVIRONMENT"))
_prewarm = os.getenv("VS_PREWARM", "0" if _railway else "1") == "1"


def _prewarm_imports():
    try:
        import akshare  # noqa: F401
        import pandas  # noqa: F401
        import openpyxl  # noqa: F401
        from scipy.optimize import brentq  # noqa: F401 — first reverse DCF
    except ImportError:
        pass


if _prewarm:
    for target in (stock._get_a_share_list, stock._get_ticker_list, _prewarm_imports):
        threading.Thread(target=target, daemon=True).start()
    _fmp_key = os.getenv("FMP_API_KEY")
    if _fmp_key:
        from modeling.data import fetch_forex_data, fetch_market_risk_premium
        for target in (fetch_forex_data, fetch_market_risk_premium):
            threading.Thread(target=target, args=(_fmp_key,), daemon=True).start()

# Independent of optional warm-ups. Local Mac uses launchd.
if _railway or os.getenv("SNAPSHOT_SCHEDULER") == "1":
    from backend.services.snapshot_scheduler import start_scheduler
    start_scheduler()


def _malloc_trim_loop():
    """Periodically return freed heap pages to the OS (Linux/glibc only).

    Python objects are released fine, but glibc keeps the freed pages: under
    sustained crawler churn of pandas DataFrames RSS climbed ~140MB/h to
    Railway's 8GB kill (2026-07-20 OOM). malloc_trim(0) walks the arenas and
    gives fully-freed pages back; gunicorn --max-requests recycling is the
    backstop for what fragmentation still pins.
    """
    import ctypes
    try:
        libc = ctypes.CDLL("libc.so.6")
        libc.malloc_trim  # AttributeError on non-glibc
    except (OSError, AttributeError):
        return  # macOS/musl: allocator returns memory on its own
    while True:
        _time.sleep(300)
        # Release expired DataFrames before asking glibc to return free pages.
        try:
            data_cache.expire_idle_entries()
            cache.expire_idle_entries()
        except Exception:
            logger.exception("Cache cleanup failed")
        try:
            libc.malloc_trim(0)
        except Exception:
            pass


threading.Thread(target=_malloc_trim_loop, daemon=True).start()

from contextlib import asynccontextmanager

from fastapi.responses import JSONResponse

from backend.fetch_guard import UpstreamBusy
from backend.mcp_server import MCPRequestMetaMiddleware, mcp as valuescope_mcp


@asynccontextmanager
async def _lifespan(app: FastAPI):
    # Sync route handlers (most of the API) run on anyio's shared thread pool,
    # default 40 tokens. Slow/hanging akshare fetches to Chinese data sources
    # (30-70s each, worse under the per-ticker lock's pile-ups) can hold every
    # thread and take the whole service down — even async /api/health and the
    # MCP handshake then time out. Raise the ceiling so a burst of slow A-share
    # fetches leaves headroom for light endpoints. Threads blocked on network
    # I/O are cheap; the real fix (bounding akshare concurrency) is separate.
    anyio.to_thread.current_default_thread_limiter().total_tokens = int(
        os.environ.get("THREAD_POOL_SIZE", "128")
    )
    # MCP streamable-HTTP transport needs its session manager running
    async with valuescope_mcp.session_manager.run():
        stop = threading.Event()
        if os.getenv("WARM_DCF_EXAMPLES", "1" if _railway and _prewarm else "0") == "1":
            threading.Thread(target=valuation.warm_examples, args=(stop,),
                             name="dcf-examples", daemon=True).start()
        try:
            yield
        finally:
            stop.set()


app = FastAPI(
    title="ValueScope API",
    description="AI-Powered Stock Valuation & Analysis API",
    version="2.0.0",
    lifespan=_lifespan,
)

# GZip — compress responses >= 500 bytes (~50% reduction for JSON)
app.add_middleware(GZipMiddleware, minimum_size=500)

# Capture client IP + X-FMP-Key for MCP quota/trial handling
app.add_middleware(MCPRequestMetaMiddleware)

# Per-IP budgets on unauthenticated /api/ traffic — outermost so throttled
# crawler requests are answered before touching the thread pool
from backend.rate_limit import RateLimitMiddleware
app.add_middleware(RateLimitMiddleware)


@app.exception_handler(UpstreamBusy)
async def _upstream_busy_handler(request: Request, exc: UpstreamBusy):
    """Concurrent-fetch limit reached → fail fast with 503 + Retry-After,
    instead of holding a worker thread and risking pool saturation."""
    return JSONResponse(
        status_code=503, content={"detail": str(exc)}, headers={"Retry-After": "5"}
    )

# CORS — allow Next.js dev server and production domains
app.add_middleware(
    CORSMiddleware,
    allow_origins=[
        "http://localhost:3000",      # Next.js dev
        "http://localhost:3001",
        "https://valuescope.app",     # production
        "https://www.valuescope.app",
    ],
    allow_origin_regex=r"https://valuescope-.*\.vercel\.app",  # Vercel preview deploys only
    allow_credentials=True,
    allow_methods=["GET", "POST", "DELETE", "OPTIONS"],
    allow_headers=["Content-Type", "Authorization", "X-FMP-Key"],
)

# Cache-Control rules for GET endpoints (path prefix → max-age in seconds)
_CACHE_RULES: list[tuple[str, int]] = [
    ("/api/stock/profile/", 300),        # 5 min — price changes
    ("/api/stock/financials/", 600),      # 10 min — quarterly data
    ("/api/stock/estimates/", 3600),      # 1 hour
    ("/api/analysis/scores/", 3600),      # 1 hour
    ("/api/analysis/valuation/", 3600),   # 1 hour
    ("/api/valuation/wacc/", 1800),       # 30 min
    ("/api/valuation/dcf-defaults/", 1800),  # 30 min
    ("/api/valuation/buffett/", 1800),    # 30 min
]

@app.middleware("http")
async def log_requests(request: Request, call_next):
    """Log every request with timing. Add Cache-Control headers for cacheable GET endpoints."""
    start = _time.time()
    response = await call_next(request)
    elapsed = (_time.time() - start) * 1000
    # Log slow requests (>5s) at WARNING level for visibility
    path = request.url.path
    level = logging.WARNING if elapsed > 5000 else logging.INFO
    logger.log(level, "%s %s %d %.0fms client=%s",
               request.method, path, response.status_code, elapsed,
               request.headers.get("x-forwarded-for", request.client.host if request.client else "-"))
    if path == "/api/valuation/dcf" and request.method == "POST":
        response.headers.append("Server-Timing", f"app;dur={elapsed:.2f}")
    # Add Cache-Control for successful GET requests
    if request.method == "GET" and response.status_code == 200:
        for prefix, max_age in _CACHE_RULES:
            if path.startswith(prefix):
                if path.upper().endswith(".HK"):
                    max_age = min(max_age, 300)
                response.headers["Cache-Control"] = f"public, max-age={max_age}"
                break
    return response

app.include_router(stock.router, prefix="/api/stock", tags=["Stock"])
app.include_router(valuation.router, prefix="/api/valuation", tags=["Valuation"])
app.include_router(relative.router, prefix="/api/analysis", tags=["Analysis"])
app.include_router(portfolio.router, prefix="/api/portfolio", tags=["Portfolio"])
app.include_router(history.router, prefix="/api/history", tags=["History"])
app.include_router(auth.router, prefix="/api/auth", tags=["Auth"])
app.include_router(admin.router, prefix="/api/admin", tags=["Admin"])

# MCP server — any MCP client (Claude, ChatGPT, Cherry Studio, …) can call
# the valuation engine at https://<host>/mcp via streamable HTTP
app.mount("/mcp", valuescope_mcp.streamable_http_app())


@app.api_route("/api/health", methods=["GET", "HEAD"])
async def health_check():
    """Basic liveness check for uptime monitors (UptimeRobot etc.).

    async on purpose: sync endpoints run in the shared threadpool, and when
    crawler traffic saturates it with slow upstream fetches, even health
    checks queue and time out. The event loop answers this one directly.
    """
    return {"status": "ok", "version": "2.0.0"}


# Dedicated limiter so the deep health check never competes for the shared anyio
# threadpool. Sync endpoints (and to_thread.run_sync's default) draw from a single
# limiter that crawler traffic can saturate — when that happens even this check
# queues past the monitor's timeout and trips a false "down" alert. Its own budget
# guarantees it always gets a worker thread.
_DEEP_HEALTH_LIMITER = anyio.CapacityLimiter(2)


@app.get("/api/health/deep")
async def deep_health_check():
    """Deep health check: verify DeepSeek & Serper API keys are valid and have quota.

    Returns per-service status so UptimeRobot keyword monitoring can alert on failures.

    async on purpose: the blocking upstream calls run on a dedicated limiter
    (_DEEP_HEALTH_LIMITER) so a saturated shared threadpool can't make this endpoint
    hang. See health_check() for the underlying threadpool-saturation issue.
    """
    return await anyio.to_thread.run_sync(
        _deep_health_check_sync, limiter=_DEEP_HEALTH_LIMITER
    )


def _deep_health_check_sync():
    import requests as _req

    result = {"status": "ok", "version": "2.0.0", "services": {}}

    # --- DeepSeek API balance check ---
    ds_key = os.environ.get("DEEPSEEK_API_KEY", "")
    if ds_key:
        try:
            resp = _req.get(
                "https://api.deepseek.com/user/balance",
                headers={"Authorization": f"Bearer {ds_key}"},
                timeout=10,
            )
            if resp.status_code == 200:
                data = resp.json()
                # data: {"is_available": true, "balance_infos": [{"currency": "CNY", "total_balance": "...", "granted_balance": "...", "topped_up_balance": "..."}]}
                balance_infos = data.get("balance_infos", [])
                total = sum(float(b.get("total_balance", 0)) for b in balance_infos)
                result["services"]["deepseek"] = {
                    "status": "ok" if data.get("is_available") and total > 0 else "warning",
                    "available": data.get("is_available", False),
                    "balance": total,
                    "currency": balance_infos[0].get("currency", "CNY") if balance_infos else "CNY",
                }
                if total <= 0 or not data.get("is_available"):
                    result["status"] = "degraded"
            else:
                result["services"]["deepseek"] = {"status": "error", "detail": f"HTTP {resp.status_code}"}
                result["status"] = "degraded"
        except Exception as e:
            result["services"]["deepseek"] = {"status": "error", "detail": str(e)}
            result["status"] = "degraded"
    else:
        result["services"]["deepseek"] = {"status": "not_configured"}

    # --- Serper API credit check ---
    serper_key = os.environ.get("SERPER_API_KEY", "")
    if serper_key:
        try:
            resp = _req.get(
                "https://google.serper.dev/account",
                headers={"X-API-KEY": serper_key},
                timeout=10,
            )
            if resp.status_code == 200:
                data = resp.json()
                credits = data.get("credits", 0)
                result["services"]["serper"] = {
                    "status": "ok" if credits > 0 else "warning",
                    "credits_remaining": credits,
                }
                if credits <= 0:
                    result["status"] = "degraded"
            else:
                result["services"]["serper"] = {"status": "error", "detail": f"HTTP {resp.status_code}"}
                result["status"] = "degraded"
        except Exception as e:
            result["services"]["serper"] = {"status": "error", "detail": str(e)}
            result["status"] = "degraded"
    else:
        result["services"]["serper"] = {"status": "not_configured"}

    return result
