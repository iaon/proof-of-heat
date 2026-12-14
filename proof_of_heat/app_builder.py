from __future__ import annotations

import json
import math
import os
from contextlib import asynccontextmanager
from dataclasses import dataclass
from datetime import datetime, timezone
from html import escape
from pathlib import Path
from typing import Any, Callable

try:  # pragma: no cover - imported lazily for endpoint typing when FastAPI is available
    from fastapi import Request
    from fastapi.openapi.docs import get_redoc_html, get_swagger_ui_html
except Exception:  # pragma: no cover - diagnostic fallback path
    Request = Any  # type: ignore[misc,assignment]
    get_redoc_html = get_swagger_ui_html = None  # type: ignore[assignment]

TEMPLATES_DIR = Path(__file__).with_name("templates")
STATIC_DIR = Path(__file__).with_name("static")

HEATING_CURVE_DEFAULTS: dict[str, Any] = {
    "slope": 6.0,
    "exponent": 0.4,
    "offset": 0.0,
    "force_max_power_below_target": True,
    "force_max_power_margin_c": 5.0,
    "min_supply_temp_c": 25.0,
    "max_supply_temp_c": 60.0,
}

NAV_LINKS_MARKUP = """<nav class="page-nav" aria-label="Page navigation">
        <a href="__ROOT_PATH__/config">Edit configuration</a>
        <span aria-hidden="true">·</span>
        <a href="__ROOT_PATH__/economics">Economics</a>
        <span aria-hidden="true">·</span>
        <a href="__ROOT_PATH__/metrics">Metrics chart</a>
        <span aria-hidden="true">·</span>
        <a href="__ROOT_PATH__/heating-curve">Heating curve</a>
        <span aria-hidden="true">·</span>
        <a href="__ROOT_PATH__/devices">Devices</a>
        <span aria-hidden="true">·</span>
        <a href="__ROOT_PATH__/docs">API docs</a>
        <span aria-hidden="true">·</span>
        <a href="__ROOT_PATH__/redoc">ReDoc</a>
    </nav>"""

DOCS_NAV_STYLE = """<style>
    .page-nav {
        font-family: system-ui, sans-serif;
        line-height: 1.6;
        margin: 16px 24px;
    }
    .page-nav a {
        color: #2563eb;
    }
    .page-nav span {
        color: #64748b;
        margin: 0 4px;
    }
</style>"""


def load_template(name: str) -> str:
    return (TEMPLATES_DIR / name).read_text(encoding="utf-8")


def render_template_text(template_name: str, replacements: dict[str, str]) -> str:
    markup = load_template(template_name)
    for key, value in replacements.items():
        markup = markup.replace(key, value)
    return markup


def _compute_static_version() -> str:
    mtimes = [
        path.stat().st_mtime_ns
        for path in STATIC_DIR.rglob("*")
        if path.is_file()
    ]
    if not mtimes:
        return "0"
    return str(max(mtimes))


STATIC_VERSION = _compute_static_version()
CONFIG_MARKUP = load_template("config.html")


@dataclass(frozen=True)
class AppBuilderDependencies:
    fastapi_cls: Any
    http_exception_cls: Any
    html_response_cls: Any
    json_response_cls: Any
    static_files_cls: Any
    background_scheduler_cls: Any
    interval_trigger_cls: Any
    whatsminer_cls: Any
    temperature_controller_cls: Any
    device_poller_cls: Any
    human_readable_mode: Callable[[str], str]
    load_settings_yaml: Callable[[], str]
    parse_settings_yaml: Callable[[str], dict[str, Any]]
    render_settings_yaml: Callable[[dict[str, Any]], str]
    save_settings_yaml: Callable[[str], dict[str, Any]]
    run_heating_mode_control: Callable[[Any | None], None]
    resolve_control_interval_seconds: Callable[[dict[str, Any]], int]


def _parse_iso_datetime(value: str | None) -> int | None:
    if not value:
        return None
    try:
        cleaned = value.replace("Z", "+00:00")
        dt = datetime.fromisoformat(cleaned)
    except ValueError:
        return None
    if dt.tzinfo is None:
        dt = dt.replace(tzinfo=timezone.utc)
    return int(dt.timestamp() * 1000)


def _coerce_float(value: Any, default: float) -> float:
    try:
        return float(value)
    except (TypeError, ValueError):
        return default


def _safe_float(value: Any) -> float | None:
    try:
        number = float(value)
    except (TypeError, ValueError):
        return None
    return number if math.isfinite(number) else None


def _safe_int(value: Any) -> int | None:
    try:
        number = int(value)
    except (OverflowError, TypeError, ValueError):
        return None
    return number


def _coerce_bool(value: Any, default: bool) -> bool:
    if isinstance(value, bool):
        return value
    if isinstance(value, str):
        lowered = value.strip().lower()
        if lowered in {"true", "1", "yes", "on"}:
            return True
        if lowered in {"false", "0", "no", "off"}:
            return False
    return default


def _normalize_heating_curve(value: Any) -> dict[str, Any]:
    curve = value if isinstance(value, dict) else {}
    slope = _coerce_float(curve.get("slope"), HEATING_CURVE_DEFAULTS["slope"])
    exponent = _coerce_float(
        curve.get("exponent"),
        HEATING_CURVE_DEFAULTS["exponent"],
    )
    offset = _coerce_float(
        curve.get("offset"),
        HEATING_CURVE_DEFAULTS["offset"],
    )
    force_max_power_below_target = _coerce_bool(
        curve.get("force_max_power_below_target"),
        HEATING_CURVE_DEFAULTS["force_max_power_below_target"],
    )
    force_max_power_margin_c = _coerce_float(
        curve.get("force_max_power_margin_c"),
        HEATING_CURVE_DEFAULTS["force_max_power_margin_c"],
    )
    min_supply_temp_c = _coerce_float(
        curve.get("min_supply_temp_c"),
        HEATING_CURVE_DEFAULTS["min_supply_temp_c"],
    )
    max_supply_temp_c = _coerce_float(
        curve.get("max_supply_temp_c"),
        HEATING_CURVE_DEFAULTS["max_supply_temp_c"],
    )
    if max_supply_temp_c < min_supply_temp_c:
        max_supply_temp_c = min_supply_temp_c
    return {
        "slope": slope,
        "exponent": exponent,
        "offset": offset,
        "force_max_power_below_target": force_max_power_below_target,
        "force_max_power_margin_c": force_max_power_margin_c,
        "min_supply_temp_c": min_supply_temp_c,
        "max_supply_temp_c": max_supply_temp_c,
    }


def _load_configured_devices(
    settings_data: dict[str, Any],
    device_type: str,
) -> list[dict[str, Any]]:
    if not isinstance(settings_data, dict):
        return []
    devices = settings_data.get("devices")
    if not isinstance(devices, dict):
        return []
    configured = devices.get(device_type)
    if not isinstance(configured, list):
        return []
    normalized: list[dict[str, Any]] = []
    for device in configured:
        if not isinstance(device, dict):
            continue
        device_id = device.get("device_id", device_type)
        if device_type in {"open_meteo", "met_no"}:
            try:
                device_id = int(device_id)
            except (TypeError, ValueError):
                continue
        normalized.append(
            {
                "device_type": device_type,
                "device_id": str(device_id),
                "type": device.get("type"),
                "config": device,
            }
        )
    return normalized


def _load_weather_devices(settings_data: dict[str, Any]) -> list[dict[str, Any]]:
    devices = _load_configured_devices(settings_data, "open_meteo")
    devices.extend(_load_configured_devices(settings_data, "met_no"))
    return devices


def _first_numeric_value(payload: dict[str, Any], keys: tuple[str, ...]) -> float | None:
    for key in keys:
        value = _safe_float(payload.get(key))
        if value is not None:
            return value
    return None


def _latest_weather_payload(
    settings_data: dict[str, Any],
    latest_payloads: dict[str, dict[str, Any]],
) -> dict[str, Any] | None:
    for source in _load_weather_devices(settings_data):
        latest = latest_payloads.get(f"{source['device_type']}:{source['device_id']}")
        if not latest:
            continue
        payload = latest.get("payload")
        if not isinstance(payload, dict):
            continue
        return {
            **payload,
            "polled_at": latest.get("timestamp"),
        }
    return None


def _normalize_weather_summary(
    weather_payload: dict[str, Any] | None,
    settings_data: dict[str, Any],
) -> dict[str, Any]:
    if not isinstance(weather_payload, dict):
        return {
            "provider": None,
            "location_name": _settings_location_name(settings_data),
            "temperature_c": None,
            "humidity_percent": None,
            "wind_speed": None,
            "weather_code": None,
            "observed_at": None,
            "polled_at": None,
            "error": None,
        }

    current = weather_payload.get("current")
    if not isinstance(current, dict):
        current = {}
    location = weather_payload.get("location")
    if not isinstance(location, dict):
        settings_location = settings_data.get("location") if isinstance(settings_data, dict) else None
        location = settings_location if isinstance(settings_location, dict) else {}

    return {
        "provider": weather_payload.get("provider"),
        "location_name": location.get("name") or _settings_location_name(settings_data),
        "temperature_c": _first_numeric_value(
            current,
            ("temperature", "temperature_2m", "air_temperature"),
        ),
        "humidity_percent": _first_numeric_value(
            current,
            ("relative_humidity", "relative_humidity_2m"),
        ),
        "wind_speed": _first_numeric_value(
            current,
            ("windspeed", "wind_speed", "wind_speed_10m"),
        ),
        "weather_code": _first_numeric_value(current, ("weathercode", "weather_code")),
        "observed_at": weather_payload.get("timestamp"),
        "polled_at": weather_payload.get("polled_at"),
        "error": weather_payload.get("error"),
    }


def _settings_location_name(settings_data: dict[str, Any]) -> str | None:
    location = settings_data.get("location") if isinstance(settings_data, dict) else None
    if not isinstance(location, dict):
        return None
    name = location.get("name")
    return str(name) if name else None


def _resolve_status_target_temperature_c(
    settings_data: dict[str, Any],
    latest_decision: dict[str, Any] | None,
    default_target_c: float,
) -> float | None:
    if isinstance(latest_decision, dict):
        decision_target = _safe_float(latest_decision.get("resolved_target_room_temp_c"))
        if decision_target is not None:
            return decision_target

    heating_mode = settings_data.get("heating_mode") if isinstance(settings_data, dict) else None
    if isinstance(heating_mode, dict):
        params = heating_mode.get("params")
        if isinstance(params, dict):
            settings_target = _safe_float(params.get("target_room_temp_c"))
            if settings_target is not None:
                return settings_target
        settings_target = _safe_float(heating_mode.get("target_room_temp_c"))
        if settings_target is not None:
            return settings_target

    return _safe_float(default_target_c)


def create_app(
    config: Any,
    deps: AppBuilderDependencies,
    *,
    logger: Any,
    app_version: str,
    app_build_time: str = "",
) -> Any:
    logger.info("Starting proof-of-heat FastAPI app version %s", app_version)
    version_label = f"{app_version} · Built {app_build_time}" if app_build_time else app_version
    config.ensure_data_dir()
    root_path = os.getenv("ROOT_PATH", "").rstrip("/")

    logger.debug("Data directory ready at %s", config.data_dir)

    history_file = Path(config.data_dir) / "history.csv"
    miner = deps.whatsminer_cls(
        host=config.miner.host,
        port=config.miner.port,
        login=config.miner.login,
        password=config.miner.password,
        timeout=config.miner.timeout,
        max_power=config.miner.max_power,
    )
    controller = deps.temperature_controller_cls(
        config=config,
        miner=miner,
        history_file=history_file,
    )

    app = deps.fastapi_cls(
        title="proof-of-heat MVP",
        version=app_version,
        root_path=root_path,
        docs_url=None,
        redoc_url=None,
    )
    app.mount("/static", deps.static_files_cls(directory=STATIC_DIR), name="static")

    settings_data = deps.parse_settings_yaml(deps.load_settings_yaml())
    device_poller = deps.device_poller_cls(settings_data, data_dir=config.data_dir)
    app.state.device_poller = device_poller
    control_scheduler: Any | None = None

    @asynccontextmanager
    async def lifespan(app_instance: Any):
        nonlocal control_scheduler
        route_paths = sorted({route.path for route in app_instance.router.routes})
        logger.info("Available routes: %s", ", ".join(route_paths))
        try:
            device_poller.start(paused=True)
            control_scheduler = deps.background_scheduler_cls()
            control_scheduler.add_job(
                deps.run_heating_mode_control,
                trigger=deps.interval_trigger_cls(
                    seconds=deps.resolve_control_interval_seconds(settings_data)
                ),
                args=[device_poller],
                id="heating-mode-control",
                replace_existing=True,
            )
            control_scheduler.start()
            deps.run_heating_mode_control(device_poller)
            # Maintenance must not acquire the DB lock before initial control reads.
            device_poller.resume()
            yield
        finally:
            device_poller.shutdown()
            if control_scheduler:
                control_scheduler.shutdown(wait=False)
                control_scheduler = None

    app.router.lifespan_context = lifespan

    def render_navigation_markup(request_root_path: str) -> str:
        return NAV_LINKS_MARKUP.replace(
            "__ROOT_PATH__",
            escape(request_root_path, quote=True),
        )

    def render_markup(markup: str, request: Request) -> str:
        request_root_path = request.scope.get("root_path", "").rstrip("/")
        return (
            markup.replace("__NAV_LINKS__", render_navigation_markup(request_root_path))
            .replace("__ROOT_PATH_JSON__", json.dumps(request_root_path))
            .replace("__ROOT_PATH__", escape(request_root_path, quote=True))
            .replace("__STATIC_VERSION__", STATIC_VERSION)
            .replace("__APP_VERSION__", escape(version_label, quote=True))
        )

    def render_docs_markup(markup: str, request: Request) -> str:
        request_root_path = request.scope.get("root_path", "").rstrip("/")
        rendered = markup.replace(
            "<body>",
            f"<body>\n    {render_navigation_markup(request_root_path)}",
            1,
        )
        return rendered.replace("</head>", f"{DOCS_NAV_STYLE}\n    </head>", 1)

    def openapi_url_for_request(request: Request) -> str:
        request_root_path = request.scope.get("root_path", "").rstrip("/")
        return f"{request_root_path}{app.openapi_url}"

    ui_markup = load_template("ui.html")
    status_page_markup = load_template("status_page.html")
    metrics_markup = load_template("metrics.html")
    economics_markup = load_template("economics.html")
    heating_curve_markup = load_template("heating_curve.html")

    @app.get("/health")
    def health() -> dict[str, str]:
        return {"status": "ok"}

    @app.get("/debug/routes")
    def debug_routes() -> dict[str, Any]:
        return {"routes": sorted({route.path for route in app.router.routes})}

    @app.get("/docs", response_class=deps.html_response_cls, include_in_schema=False)
    def swagger_docs(request: Request) -> Any:
        if get_swagger_ui_html is None:
            return deps.html_response_cls(
                render_markup("<!doctype html><h1>API docs</h1>__NAV_LINKS__", request)
            )
        response = get_swagger_ui_html(
            openapi_url=openapi_url_for_request(request),
            title=f"{app.title} - API docs",
        )
        return deps.html_response_cls(render_docs_markup(response.body.decode(), request))

    @app.get("/redoc", response_class=deps.html_response_cls, include_in_schema=False)
    def redoc_docs(request: Request) -> Any:
        if get_redoc_html is None:
            return deps.html_response_cls(
                render_markup("<!doctype html><h1>ReDoc</h1>__NAV_LINKS__", request)
            )
        response = get_redoc_html(
            openapi_url=openapi_url_for_request(request),
            title=f"{app.title} - ReDoc",
        )
        return deps.html_response_cls(render_docs_markup(response.body.decode(), request))

    @app.get("/", response_class=deps.html_response_cls, include_in_schema=False)
    @app.get("/ui", response_class=deps.html_response_cls, include_in_schema=False)
    def ui(request: Request) -> Any:
        return deps.html_response_cls(render_markup(ui_markup, request))

    @app.get("/status-page", response_class=deps.html_response_cls, include_in_schema=False)
    @app.get("/status-page/", response_class=deps.html_response_cls, include_in_schema=False)
    def status_page(request: Request) -> Any:
        return deps.html_response_cls(render_markup(status_page_markup, request))

    @app.get("/config", response_class=deps.html_response_cls, include_in_schema=False)
    @app.get("/config/", response_class=deps.html_response_cls, include_in_schema=False)
    def config_editor(request: Request) -> Any:
        return deps.html_response_cls(render_markup(CONFIG_MARKUP, request))

    @app.get("/metrics", response_class=deps.html_response_cls, include_in_schema=False)
    @app.get("/metrics/", response_class=deps.html_response_cls, include_in_schema=False)
    def metrics_view(request: Request) -> Any:
        return deps.html_response_cls(render_markup(metrics_markup, request))

    @app.get("/economics", response_class=deps.html_response_cls, include_in_schema=False)
    @app.get("/economics/", response_class=deps.html_response_cls, include_in_schema=False)
    def economics_view(request: Request) -> Any:
        return deps.html_response_cls(render_markup(economics_markup, request))

    @app.get("/heating-curve", response_class=deps.html_response_cls, include_in_schema=False)
    @app.get("/heating-curve/", response_class=deps.html_response_cls, include_in_schema=False)
    def heating_curve_view(request: Request) -> Any:
        return deps.html_response_cls(render_markup(heating_curve_markup, request))

    @app.get("/api/config")
    @app.get("/api/config/")
    def get_config() -> dict[str, Any]:
        raw_yaml = deps.load_settings_yaml()
        parsed = deps.parse_settings_yaml(raw_yaml)
        return {"raw_yaml": raw_yaml, "parsed": parsed}

    @app.post("/api/config")
    @app.post("/api/config/")
    def update_config(payload: dict[str, Any]) -> dict[str, Any]:
        nonlocal settings_data
        raw_yaml = payload.get("raw_yaml")
        if not isinstance(raw_yaml, str):
            raise deps.http_exception_cls(status_code=400, detail="raw_yaml must be a string")
        try:
            parsed = deps.save_settings_yaml(raw_yaml)
        except ValueError as exc:
            raise deps.http_exception_cls(status_code=400, detail=str(exc)) from exc
        settings_data = parsed
        device_poller.update_settings(parsed)
        if control_scheduler:
            control_scheduler.reschedule_job(
                "heating-mode-control",
                trigger=deps.interval_trigger_cls(
                    seconds=deps.resolve_control_interval_seconds(parsed)
                ),
            )
        return {"parsed": parsed}

    @app.get("/api/heating-curve")
    @app.get("/api/heating-curve/")
    def get_heating_curve() -> dict[str, Any]:
        raw_yaml = deps.load_settings_yaml()
        parsed = deps.parse_settings_yaml(raw_yaml)
        return {"data": _normalize_heating_curve(parsed.get("heating_curve"))}

    @app.post("/api/heating-curve")
    @app.post("/api/heating-curve/")
    def update_heating_curve(payload: dict[str, Any]) -> dict[str, Any]:
        heating_curve = _normalize_heating_curve(payload)
        raw_yaml = deps.load_settings_yaml()
        parsed = deps.parse_settings_yaml(raw_yaml)
        parsed["heating_curve"] = heating_curve
        rendered_yaml = deps.render_settings_yaml(parsed)
        saved = deps.save_settings_yaml(rendered_yaml)
        device_poller.update_settings(saved)
        return {"data": _normalize_heating_curve(saved.get("heating_curve"))}

    @app.get("/api/metrics/device-types")
    def list_metric_device_types() -> dict[str, list[str]]:
        return {
            "device_types": [
                device_type
                for device_type in device_poller.list_metric_device_types()
                if device_type != "economics"
            ]
        }

    @app.get("/api/metrics/catalog")
    def get_metrics_catalog() -> dict[str, Any]:
        status = device_poller.get_metric_catalog_status()
        status["catalog"].pop("economics", None)
        return status

    @app.get("/api/metrics/device-ids")
    def list_metric_device_ids(device_type: str) -> dict[str, list[str]]:
        if not device_type:
            raise deps.http_exception_cls(status_code=400, detail="device_type is required")
        return {"device_ids": device_poller.list_metric_device_ids(device_type)}

    @app.get("/api/metrics/metric-names")
    def list_metric_names(device_type: str, device_id: str) -> dict[str, list[str]]:
        if not device_type or not device_id:
            raise deps.http_exception_cls(status_code=400, detail="device_type and device_id required")
        return {"metrics": device_poller.list_metric_names(device_type, device_id)}

    @app.get("/api/metrics/data")
    def get_metric_data(
        device_type: str,
        device_id: str,
        metric: str,
        start: str | None = None,
        end: str | None = None,
    ) -> dict[str, Any]:
        if not device_type or not device_id or not metric:
            raise deps.http_exception_cls(
                status_code=400,
                detail="device_type, device_id, metric required",
            )
        start_ms = _parse_iso_datetime(start)
        end_ms = _parse_iso_datetime(end)
        points = device_poller.get_metric_series(
            device_type=device_type,
            device_id=device_id,
            metric=metric,
            start_ms=start_ms,
            end_ms=end_ms,
        )
        return {"points": points}

    @app.get("/api/control-inputs/latest")
    @app.get("/api/control-inputs/latest/")
    def get_latest_control_inputs() -> dict[str, Any]:
        return {"data": device_poller.get_latest_control_inputs()}

    @app.get("/api/control-decisions/latest")
    @app.get("/api/control-decisions/latest/")
    def get_latest_control_decision() -> dict[str, Any]:
        return {"data": device_poller.get_latest_control_decision()}

    @app.get("/api/status-summary")
    @app.get("/api/status-summary/")
    def get_status_summary() -> dict[str, Any]:
        raw_yaml = deps.load_settings_yaml()
        parsed = deps.parse_settings_yaml(raw_yaml)
        latest_payloads = device_poller.get_latest_payloads()
        latest_control_inputs = device_poller.get_latest_control_inputs()
        latest_control_decision = device_poller.get_latest_control_decision()
        if not isinstance(latest_control_inputs, dict):
            latest_control_inputs = None
        if not isinstance(latest_control_decision, dict):
            latest_control_decision = None

        weather_payload = _latest_weather_payload(parsed, latest_payloads)
        return {
            "weather": _normalize_weather_summary(weather_payload, parsed),
            "indoor_temperature_c": (
                _safe_float(latest_control_inputs.get("indoor_temp"))
                if latest_control_inputs
                else None
            ),
            "target_temperature_c": _resolve_status_target_temperature_c(
                parsed,
                latest_control_decision,
                config.target_temperature_c,
            ),
            "supply_temperature_c": (
                _safe_float(latest_control_inputs.get("supply_temp"))
                if latest_control_inputs
                else None
            ),
            "power_w": (
                _safe_float(latest_control_inputs.get("power"))
                if latest_control_inputs
                else None
            ),
            "mode": config.mode,
            "mode_label": deps.human_readable_mode(config.mode),
            "updated_at_ms": (
                _safe_int(latest_control_inputs.get("ts"))
                if latest_control_inputs and latest_control_inputs.get("ts") is not None
                else None
            ),
            "sources": {
                "indoor_temperature": (
                    latest_control_inputs.get("indoor_temp_source")
                    if latest_control_inputs
                    else None
                ),
                "supply_temperature": (
                    latest_control_inputs.get("supply_temp_source")
                    if latest_control_inputs
                    else None
                ),
                "power": (
                    latest_control_inputs.get("power_sources")
                    if latest_control_inputs
                    else []
                ),
            },
        }

    @app.get("/api/economics/current")
    @app.get("/api/economics/current/")
    def get_latest_economics() -> dict[str, Any]:
        latest_payload = device_poller.get_latest_payloads().get("economics:market")
        if not isinstance(latest_payload, dict):
            return {"data": None, "errors": [], "polled_at": None}
        payload = latest_payload.get("payload")
        if not isinstance(payload, dict):
            return {"data": None, "errors": [], "polled_at": latest_payload.get("timestamp")}
        derived = payload.get("derived")
        errors = payload.get("errors")
        return {
            "data": derived if isinstance(derived, dict) else None,
            "errors": errors if isinstance(errors, list) else [],
            "polled_at": latest_payload.get("timestamp"),
        }

    @app.get("/api/economics/catalog")
    @app.get("/api/economics/catalog/")
    def get_economics_catalog() -> dict[str, Any]:
        return device_poller.get_economics_metadata()

    @app.get("/api/economics/data")
    @app.get("/api/economics/data/")
    def get_economics_data(
        metric: str,
        start: str | None = None,
        end: str | None = None,
    ) -> dict[str, Any]:
        if not metric:
            raise deps.http_exception_cls(status_code=400, detail="metric required")
        start_ms = _parse_iso_datetime(start)
        end_ms = _parse_iso_datetime(end)
        points = device_poller.get_metric_series(
            device_type="economics",
            device_id="market",
            metric=metric,
            start_ms=start_ms,
            end_ms=end_ms,
        )
        return {"points": points}

    @app.get("/api/database/vacuum")
    @app.get("/api/database/vacuum/")
    def get_database_vacuum_status() -> dict[str, Any]:
        return device_poller.get_database_vacuum_status()

    @app.post("/api/database/vacuum")
    @app.post("/api/database/vacuum/")
    def run_database_vacuum(payload: dict[str, Any] | None = None) -> dict[str, Any]:
        if payload is None:
            payload = {}
        if not isinstance(payload, dict):
            raise deps.http_exception_cls(status_code=400, detail="payload must be a JSON object")
        return device_poller.run_database_vacuum(force=bool(payload.get("force")))

    @app.get("/status")
    def status() -> dict[str, Any]:
        miner_status = miner.fetch_status()
        snapshot = controller.record_snapshot(indoor_temp_c=21.0, miner_status=miner_status)
        raw_yaml = deps.load_settings_yaml()
        parsed = deps.parse_settings_yaml(raw_yaml)
        latest_payloads = device_poller.get_latest_payloads()
        weather_payload = _latest_weather_payload(parsed, latest_payloads)
        return {
            "mode": config.mode,
            "mode_label": deps.human_readable_mode(config.mode),
            "target_temperature_c": config.target_temperature_c,
            "weather": weather_payload,
            "latest_snapshot": {
                "timestamp": snapshot.timestamp,
                "indoor_temp_c": snapshot.indoor_temp_c,
                "miner_status": snapshot.miner_status,
            },
        }

    @app.post("/mode/{mode}")
    def change_mode(mode: str) -> Any:
        if mode not in {"comfort", "eco", "off"}:
            raise deps.http_exception_cls(status_code=400, detail="Unsupported mode")
        controller.set_mode(mode)
        return deps.json_response_cls(
            {"mode": mode, "mode_label": deps.human_readable_mode(mode)}
        )

    @app.post("/target-temperature")
    def set_target(temp_c: float) -> dict[str, float]:
        controller.set_target(temp_c)
        return {"target_temperature_c": temp_c}

    @app.post("/miner/{action}")
    def control_miner(action: str) -> dict[str, Any]:
        if action == "start":
            return miner.start()
        if action == "stop":
            return miner.stop()
        raise deps.http_exception_cls(status_code=400, detail="Unsupported action")

    @app.post("/miner/power-limit")
    def set_power_limit(watts: int) -> dict[str, Any]:
        return miner.set_power_limit(watts)

    @app.get("/devices", response_class=deps.html_response_cls, include_in_schema=False)
    @app.get("/devices/", response_class=deps.html_response_cls, include_in_schema=False)
    def devices_view(request: Request) -> Any:
        raw_yaml = deps.load_settings_yaml()
        parsed = deps.parse_settings_yaml(raw_yaml)
        latest_payloads = device_poller.get_latest_payloads()

        cards = []
        for device_type in ("zont", "whatsminer", "open_meteo", "met_no"):
            for device in _load_configured_devices(parsed, device_type):
                label = f"{device_type} {device['device_id']}"
                if device.get("type"):
                    label = f"{label} ({device['type']})"
                payload = latest_payloads.get(f"{device_type}:{device['device_id']}", {})
                cards.append((label, payload))

        card_markup = "".join(
            render_template_text(
                "device_card.html",
                {
                    "__DEVICE_LABEL__": escape(str(label)),
                    "__DEVICE_PAYLOAD__": escape(
                        json.dumps(payload, ensure_ascii=False, indent=2)
                    ),
                },
            )
            for label, payload in cards
        )

        page_markup = render_template_text(
            "devices.html",
            {
                "__DEVICE_CARDS__": card_markup
                or '<p class="muted">No devices configured.</p>',
            },
        )
        return deps.html_response_cls(render_markup(page_markup, request))

    return app
