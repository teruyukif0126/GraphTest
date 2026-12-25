"""graph.yaml から LangGraph を組み立て、実行し、実行状況を記録する。"""
import json
import operator
import threading
import time
from pathlib import Path
from typing import Annotated, TypedDict

import yaml
from langgraph.graph import END, START, StateGraph

import nodes as node_impl

ROOT = Path(__file__).parent
GRAPH_FILE = ROOT / "graph.yaml"
RUNS_DIR = ROOT / "runs"


class State(TypedDict, total=False):
    log: Annotated[list[str], operator.add]
    attempts: int
    route: str
    spec: str
    test_output: str
    cost: Annotated[float, operator.add]


# ---- 実行状況（ビューアが読む） ----
_lock = threading.Lock()
STATUS = {"status": "idle", "current": None, "visits": {}, "events": [], "taken": []}


def _update(**kw):
    with _lock:
        STATUS.update(kw)


def _event(node, phase, msg=""):
    with _lock:
        STATUS["events"].append({"t": time.strftime("%H:%M:%S"),
                                 "node": node, "phase": phase, "msg": msg})


def status_snapshot():
    with _lock:
        return json.loads(json.dumps(STATUS))


# ---- 組み立て ----
def load_def():
    return yaml.safe_load(GRAPH_FILE.read_text(encoding="utf-8"))


def _target(name):
    return END if name == "END" else name


def build(gdef):
    cfg = gdef.get("settings", {})
    g = StateGraph(State)

    for nid, meta in gdef["nodes"].items():
        fn = node_impl.REGISTRY.get(nid) or node_impl.generic(nid, meta.get("label", nid))

        def wrapped(state, _fn=fn, _id=nid):
            with _lock:
                STATUS["current"] = _id
                STATUS["visits"][_id] = STATUS["visits"].get(_id, 0) + 1
            _event(_id, "start")
            ncfg = {**cfg, "emit": lambda msg, _n=_id: _event(_n, "progress", msg)}
            out = _fn(state, ncfg) or {}
            if out.get("cost"):
                with _lock:
                    STATUS["cost"] = STATUS.get("cost", 0.0) + out["cost"]
            _event(_id, "end", " / ".join(out.get("log", [])))
            return out

        g.add_node(nid, wrapped)

    g.add_edge(START, gdef["start"])

    for e in gdef["edges"]:
        if isinstance(e, str):
            a, b = [s.strip() for s in e.split("->")]
            g.add_edge(a, _target(b))
        else:
            src, when = e["from"], e["when"]

            def router(state, _src=src, _keys=list(when)):
                route = state.get("route") or _keys[0]
                with _lock:
                    STATUS["taken"].append({"from": _src, "label": route})
                return route

            g.add_conditional_edges(src, router, {k: _target(v) for k, v in when.items()})

    return g.compile()


# ---- 図（コンパイル済みグラフから生成） ----
def to_mermaid(app, gdef):
    meta = gdef["nodes"]
    dg = app.get_graph()
    lines = ["flowchart TD"]
    for nid in dg.nodes:
        if nid == START:
            lines.append(f'  {nid}(["開始"])')
        elif nid == END:
            lines.append(f'  {nid}(["終了"])')
        else:
            m = meta.get(nid, {})
            lines.append(f'  {nid}["{m.get("label", nid)}"]')
            lines.append(f"  class {nid} k_{m.get('kind', 'auto')}")
    for e in dg.edges:
        if e.conditional:
            label = e.data or ""
            lines.append(f"  {e.source} -. {label} .-> {e.target}")
        else:
            lines.append(f"  {e.source} --> {e.target}")
    return "\n".join(lines)


def graph_info():
    gdef = load_def()
    app = build(gdef)
    return {"name": gdef.get("name", ""), "mermaid": to_mermaid(app, gdef),
            "nodes": gdef["nodes"], "mode": gdef.get("settings", {}).get("mode", "mock")}


# ---- 実行 ----
def run():
    gdef = load_def()
    app = build(gdef)
    _update(status="running", current=None, visits={}, events=[], taken=[], cost=0.0,
            mode=gdef.get("settings", {}).get("mode", "mock"),
            started=time.strftime("%Y-%m-%d %H:%M:%S"))
    try:
        final = app.invoke({"log": [], "attempts": 0, "cost": 0.0})
        _update(status="done", current=None, result=final.get("log", []))
    except Exception as ex:  # noqa: BLE001
        _event(STATUS.get("current") or "-", "error", repr(ex))
        _update(status="error")
    RUNS_DIR.mkdir(exist_ok=True)
    (RUNS_DIR / "last_run.json").write_text(
        json.dumps(status_snapshot(), ensure_ascii=False, indent=2), encoding="utf-8")


def run_async():
    if STATUS["status"] == "running":
        return False
    threading.Thread(target=run, daemon=True).start()
    return True


if __name__ == "__main__":
    print(graph_info()["mermaid"])
    run()
    print(json.dumps(status_snapshot()["result"], ensure_ascii=False, indent=2))
