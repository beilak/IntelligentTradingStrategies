import ast
import dataclasses
import importlib
import inspect
import sys
from typing import Any

from fastapi import Depends, FastAPI, HTTPException
from fastapi.middleware.cors import CORSMiddleware
from pydantic import BaseModel, Field
from sqlalchemy import select
from sqlalchemy.orm import Session

from its.authz.context import AuthContext
from its.authz.dependencies import require_permissions
from its.authz.permissions import Permissions
from its.db.models.strategy import TradingStrategyProductionState
from its.db.session import get_session
from its.event_log.integration import install_event_log
from its.observability import install_observability
from its.strategies_model.core.trading_strategy import TradingStrategyBuilder
from services.strategy_backend.app.backtest import router as backtest_router
from services.strategy_backend.app.comparison import router as comparison_router
from services.strategy_backend.app.cpcv import router as cpcv_router
from services.strategy_backend.app.risk_model import router as risk_model_router
from services.strategy_backend.app.trading_strategy_backtest import (
    router as trading_strategy_backtest_router,
)
from services.strategy_backend.app.walk_forward import router as walk_forward_router

API_PREFIX = "/api/v1"

REGISTRIES = [
    {
        "id": "pre_selection",
        "title": "Pre-selections",
        "module": "its.strategies.core.selectors",
        "role": "Filters the starting asset universe before scoring and allocation.",
    },
    {
        "id": "signal_model",
        "title": "Signal Models",
        "module": "its.strategies.core.signals",
        "role": "Scores, ranks, predicts, or otherwise adjusts priorities of assets.",
    },
    {
        "id": "allocation",
        "title": "Allocation",
        "module": "its.strategies.core.optimization",
        "role": "Builds portfolio weights from the filtered/scored universe.",
    },
    {
        "id": "strategy_model",
        "title": "Ready Models",
        "module": "its.strategies.models",
        "role": "Complete model builders registered for modelers.",
    },
    {
        "id": "trading_strategy_model",
        "title": "Trading Strategies",
        "module": "its.strategies_model.model",
        "role": "Full trading strategies: portfolio core plus execution rules such as stop loss and take profit.",
    },
]


class TradingStrategyProductionStateRequest(BaseModel):
    is_prod_ready: bool
    comment: str | None = Field(default=None, max_length=1000)


def create_app() -> FastAPI:
    app = FastAPI(
        title="ITS Strategy Backend",
        description="Strategy component registry API for Intelligent Trading Strategies",
        version="0.1.0",
        docs_url=f"{API_PREFIX}/docs",
        openapi_url=f"{API_PREFIX}/openapi.json",
    )
    app.add_middleware(
        CORSMiddleware,
        allow_origins=["*"],
        allow_credentials=False,
        allow_methods=["*"],
        allow_headers=["*"],
    )
    install_observability(app, service_name="strategy-backend")
    install_event_log(app, service_name="strategy-backend")
    app.include_router(backtest_router, prefix=API_PREFIX)
    app.include_router(comparison_router, prefix=API_PREFIX)
    app.include_router(cpcv_router, prefix=API_PREFIX)
    app.include_router(risk_model_router, prefix=API_PREFIX)
    app.include_router(trading_strategy_backtest_router, prefix=API_PREFIX)
    app.include_router(walk_forward_router, prefix=API_PREFIX)

    @app.get(f"{API_PREFIX}/health")
    async def health() -> dict[str, str]:
        return {"status": "ok"}

    @app.get(f"{API_PREFIX}/registry")
    async def registry(
        _auth: AuthContext = Depends(
            require_permissions(Permissions.STRATEGY_COMPONENT_READ)
        ),
    ) -> dict[str, Any]:
        groups = [load_registry_group(registry_info) for registry_info in REGISTRIES]
        return {
            "groups": groups,
            "models": next(
                group["items"] for group in groups if group["id"] == "strategy_model"
            ),
            "trading_strategies": next(
                group["items"]
                for group in groups
                if group["id"] == "trading_strategy_model"
            ),
            "strategy_type": describe_strategy_type(),
        }

    @app.get(f"{API_PREFIX}/models")
    async def models(
        _auth: AuthContext = Depends(
            require_permissions(Permissions.STRATEGY_MODEL_READ)
        ),
    ) -> dict[str, Any]:
        group = load_registry_group(get_registry_info("strategy_model"))
        return {"items": group["items"]}

    @app.get(f"{API_PREFIX}/models/{{model_name}}")
    async def model_detail(
        model_name: str,
        _auth: AuthContext = Depends(
            require_permissions(Permissions.STRATEGY_MODEL_READ)
        ),
    ) -> dict[str, Any]:
        model_group = load_registry_group(get_registry_info("strategy_model"))
        model_item = next(
            (item for item in model_group["items"] if item["name"] == model_name),
            None,
        )
        if model_item is None:
            raise HTTPException(status_code=404, detail="Model is not registered.")

        component_groups = [
            load_registry_group(info)
            for info in REGISTRIES
            if info["id"] != "strategy_model"
        ]
        model_obj = import_object(model_item["module"], model_item["name"])
        backtest_defaults = getattr(model_obj, "BACKTEST_DEFAULTS", None)
        return {
            **model_item,
            **({"backtest_defaults": backtest_defaults} if backtest_defaults else {}),
            "composition": inspect_model_composition(model_obj, component_groups),
            "component_groups": component_groups,
            "future_reports": [
                {"id": "cpcv", "title": "CPCV", "status": "available"},
                {"id": "walk_forward", "title": "WalkForward", "status": "available"},
                {"id": "backtesting", "title": "Backtesting", "status": "available"},
                {"id": "risk_models", "title": "Risk Models", "status": "available"},
            ],
        }

    @app.get(f"{API_PREFIX}/trading-strategies")
    async def trading_strategies(
        session: Session = Depends(get_session),
        _auth: AuthContext = Depends(
            require_permissions(Permissions.STRATEGY_MODEL_READ)
        ),
    ) -> dict[str, Any]:
        group = load_registry_group(get_registry_info("trading_strategy_model"))
        states = {
            row.strategy_name: row
            for row in session.execute(
                select(TradingStrategyProductionState)
            ).scalars()
        }
        items = [
            {
                **item,
                "production_state": serialize_production_state(
                    states.get(item["name"]), strategy_name=item["name"]
                ),
            }
            for item in group["items"]
        ]
        return {"items": items}

    @app.get(f"{API_PREFIX}/trading-strategies/{{strategy_name}}")
    async def trading_strategy_detail(
        strategy_name: str,
        session: Session = Depends(get_session),
        _auth: AuthContext = Depends(
            require_permissions(Permissions.STRATEGY_MODEL_READ)
        ),
    ) -> dict[str, Any]:
        strategy_group = load_registry_group(
            get_registry_info("trading_strategy_model")
        )
        strategy_item = next(
            (item for item in strategy_group["items"] if item["name"] == strategy_name),
            None,
        )
        if strategy_item is None:
            raise HTTPException(
                status_code=404, detail="Trading strategy is not registered."
            )

        component_groups = [
            load_registry_group(get_registry_info("strategy_model")),
            load_registry_group(
                {
                    "id": "trading_policy",
                    "title": "Trading Policies",
                    "module": "its.strategies_model.core",
                    "role": "Position lifecycle policies used by full trading strategies.",
                }
            ),
        ]
        strategy_obj = import_object(strategy_item["module"], strategy_item["name"])
        backtest_defaults = getattr(strategy_obj, "BACKTEST_DEFAULTS", None)
        state = session.execute(
            select(TradingStrategyProductionState).where(
                TradingStrategyProductionState.strategy_name == strategy_name
            )
        ).scalar_one_or_none()
        return {
            **strategy_item,
            **({"backtest_defaults": backtest_defaults} if backtest_defaults else {}),
            "composition": inspect_trading_strategy_composition(
                strategy_obj,
                component_groups,
            ),
            "production_state": serialize_production_state(
                state, strategy_name=strategy_name
            ),
            "component_groups": component_groups,
            "future_reports": [
                {"id": "backtesting", "title": "Backtesting", "status": "available"},
            ],
        }

    @app.get(f"{API_PREFIX}/trading-strategies/prod-ready")
    async def list_prod_ready_trading_strategies(
        session: Session = Depends(get_session),
        _auth: AuthContext = Depends(
            require_permissions(Permissions.STRATEGY_MODEL_READ)
        ),
    ) -> dict[str, Any]:
        rows = (
            session.execute(
                select(TradingStrategyProductionState).where(
                    TradingStrategyProductionState.is_prod_ready.is_(True)
                )
            )
            .scalars()
            .all()
        )
        items = sorted(
            (serialize_production_state(row) for row in rows),
            key=lambda item: item["strategy_name"],
        )
        return {"items": items}

    @app.put(f"{API_PREFIX}/trading-strategies/{{strategy_name}}/prod-ready")
    async def set_trading_strategy_prod_ready(
        strategy_name: str,
        payload: TradingStrategyProductionStateRequest,
        session: Session = Depends(get_session),
        auth: AuthContext = Depends(require_permissions(Permissions.STRATEGY_MODEL_UPDATE)),
    ) -> dict[str, Any]:
        strategy_group = load_registry_group(
            get_registry_info("trading_strategy_model")
        )
        strategy_exists = any(
            item["name"] == strategy_name for item in strategy_group["items"]
        )
        if not strategy_exists:
            raise HTTPException(
                status_code=404, detail="Trading strategy is not registered."
            )

        row = session.execute(
            select(TradingStrategyProductionState).where(
                TradingStrategyProductionState.strategy_name == strategy_name
            )
        ).scalar_one_or_none()
        if row is None:
            row = TradingStrategyProductionState(strategy_name=strategy_name)
            session.add(row)

        row.is_prod_ready = payload.is_prod_ready
        row.comment = payload.comment.strip() if payload.comment else None
        row.updated_by_user_id = auth.user_id
        session.commit()
        session.refresh(row)
        return {"item": serialize_production_state(row)}

    @app.get(f"{API_PREFIX}/strategy-type")
    async def strategy_type(
        _auth: AuthContext = Depends(
            require_permissions(Permissions.STRATEGY_COMPONENT_READ)
        ),
    ) -> dict[str, Any]:
        return describe_strategy_type()

    return app


def get_registry_info(registry_id: str) -> dict[str, str]:
    return next(info for info in REGISTRIES if info["id"] == registry_id)


def load_registry_group(registry_info: dict[str, str]) -> dict[str, Any]:
    module_name = registry_info["module"]
    module = import_fresh_module(module_name)
    names = list(getattr(module, "__all__", []))
    items = []

    for name in names:
        obj = getattr(module, name, None)
        if obj is None:
            items.append(
                {
                    "name": name,
                    "module": module_name,
                    "kind": "missing",
                    "status": "missing",
                    "description": "",
                    "signature": "",
                    "parameters": [],
                    "source_path": "",
                }
            )
            continue

        items.append(describe_object(obj, fallback_module=module_name))

    return {**registry_info, "items": items, "count": len(items)}


def import_fresh_module(module_name: str) -> Any:
    for name in sorted(sys.modules, reverse=True):
        if name == module_name or name.startswith(f"{module_name}."):
            del sys.modules[name]
    return importlib.import_module(module_name)


def describe_object(obj: Any, fallback_module: str | None = None) -> dict[str, Any]:
    return {
        "name": getattr(obj, "__name__", str(obj)),
        "module": getattr(obj, "__module__", fallback_module or ""),
        "kind": object_kind(obj),
        "status": "registered",
        "description": compact_doc(inspect.getdoc(obj) or ""),
        "signature": get_signature(obj),
        "parameters": get_parameters(obj),
        "source_path": get_source_path(obj),
    }


def object_kind(obj: Any) -> str:
    if inspect.isclass(obj):
        return "class"
    if inspect.isfunction(obj):
        return "function"
    return type(obj).__name__


def compact_doc(doc: str, limit: int = 700) -> str:
    paragraphs = [part.strip() for part in doc.split("\n\n") if part.strip()]
    text = paragraphs[0] if paragraphs else doc.strip()
    text = " ".join(line.strip() for line in text.splitlines() if line.strip())
    if len(text) <= limit:
        return text
    return f"{text[: limit - 1].rstrip()}..."


def get_signature(obj: Any) -> str:
    target = obj.__init__ if inspect.isclass(obj) else obj
    try:
        signature = str(inspect.signature(target))
    except (TypeError, ValueError):
        return ""
    return signature.replace("(self, ", "(").replace("(self)", "()")


def get_parameters(obj: Any) -> list[dict[str, str]]:
    target = obj.__init__ if inspect.isclass(obj) else obj
    try:
        parameters = inspect.signature(target).parameters.values()
    except (TypeError, ValueError):
        return []

    result = []
    for parameter in parameters:
        if parameter.name == "self":
            continue
        result.append(
            {
                "name": parameter.name,
                "default": (
                    ""
                    if parameter.default is inspect._empty
                    else repr(parameter.default)
                ),
                "annotation": annotation_to_string(parameter.annotation),
                "kind": str(parameter.kind),
            }
        )
    return result


def annotation_to_string(annotation: Any) -> str:
    if annotation is inspect._empty:
        return ""
    return getattr(annotation, "__name__", str(annotation).replace("typing.", ""))


def get_source_path(obj: Any) -> str:
    try:
        return inspect.getsourcefile(obj) or ""
    except TypeError:
        return ""


def import_object(module_name: str, object_name: str) -> Any:
    module = importlib.import_module(module_name)
    return getattr(module, object_name)


def inspect_model_composition(
    model_obj: Any,
    component_groups: list[dict[str, Any]],
) -> dict[str, Any]:
    source = get_source(model_obj)
    registered_components = [
        item
        for group in component_groups
        for item in group["items"]
        if item["status"] == "registered" and item["name"] in source
    ]

    return {
        "steps": inspect_pipeline_steps(source, component_groups),
        "registered_components": registered_components,
        "source_excerpt": source,
    }


def inspect_trading_strategy_composition(
    strategy_obj: Any,
    component_groups: list[dict[str, Any]],
) -> dict[str, Any]:
    source = "\n\n".join(
        get_source(builder).rstrip()
        for builder in reversed(strategy_obj.__mro__)
        if builder is not TradingStrategyBuilder
        and issubclass(builder, TradingStrategyBuilder)
    )
    helper_names = {
        "PositionContext",
        "PositionExitDecision",
        "PositionExitPolicy",
        "TradingStrategy",
        "TradingStrategyBuilder",
        "TradingStrategyProtocol",
    }
    registered_components = [
        item
        for group in component_groups
        for item in group["items"]
        if item["status"] == "registered"
        and item["name"] != getattr(strategy_obj, "__name__", "")
        and item["name"] not in helper_names
        and item["name"] in source
    ]

    return {
        "steps": [
            {
                "step": step_name_for_component(item, component_groups),
                "component": item["name"],
                "category": group_id_for_component(item, component_groups),
            }
            for item in registered_components
        ],
        "registered_components": registered_components,
        "source_excerpt": source,
    }


def group_id_for_component(
    component: dict[str, Any],
    component_groups: list[dict[str, Any]],
) -> str:
    for group in component_groups:
        if any(item["name"] == component["name"] for item in group["items"]):
            return group["id"]
    return "unknown"


def step_name_for_component(
    component: dict[str, Any],
    component_groups: list[dict[str, Any]],
) -> str:
    group_id = group_id_for_component(component, component_groups)
    if group_id == "strategy_model":
        return "core_strategy"
    if group_id == "trading_policy":
        return "exit_policy"
    return group_id


def get_source(obj: Any) -> str:
    try:
        return inspect.getsource(obj)
    except (OSError, TypeError):
        return ""


def inspect_pipeline_steps(
    source: str,
    component_groups: list[dict[str, Any]],
) -> list[dict[str, str]]:
    if not source:
        return []

    component_index = {
        item["name"]: group["id"]
        for group in component_groups
        for item in group["items"]
    }
    steps = []

    try:
        tree = ast.parse(source)
    except SyntaxError:
        return steps

    for node in ast.walk(tree):
        if not isinstance(node, ast.Tuple) or len(node.elts) != 2:
            continue
        if not isinstance(node.elts[0], ast.Constant) or not isinstance(
            node.elts[0].value, str
        ):
            continue
        component_name = call_name(node.elts[1])
        if not component_name:
            continue
        steps.append(
            {
                "step": node.elts[0].value,
                "component": component_name,
                "category": component_index.get(component_name, "unknown"),
            }
        )

    return steps


def call_name(node: ast.AST) -> str:
    if isinstance(node, ast.Call):
        return call_name(node.func)
    if isinstance(node, ast.Name):
        return node.id
    if isinstance(node, ast.Attribute):
        return node.attr
    return ""


def describe_strategy_type() -> dict[str, Any]:
    from its.strategies.core.types.strategy_types import Strategy

    fields = []
    if dataclasses.is_dataclass(Strategy):
        fields = [
            {
                "name": field.name,
                "type": annotation_to_string(field.type),
                "default": (
                    "" if field.default is dataclasses.MISSING else repr(field.default)
                ),
            }
            for field in dataclasses.fields(Strategy)
        ]

    return {
        "name": "Strategy",
        "module": Strategy.__module__,
        "description": inspect.getdoc(Strategy) or "",
        "fields": fields,
    }


def serialize_production_state(
    state: TradingStrategyProductionState | None,
    strategy_name: str | None = None,
) -> dict[str, Any]:
    if state is None:
        return {
            "strategy_name": strategy_name,
            "is_prod_ready": False,
            "comment": None,
            "updated_by_user_id": None,
            "updated_at": None,
        }
    return {
        "strategy_name": state.strategy_name,
        "is_prod_ready": state.is_prod_ready,
        "comment": state.comment,
        "updated_by_user_id": str(state.updated_by_user_id)
        if state.updated_by_user_id
        else None,
        "updated_at": state.updated_at.isoformat() if state.updated_at else None,
    }


app = create_app()
