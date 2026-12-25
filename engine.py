"""機能一覧（features.yaml）と工程（graphs/*.yaml）から LangGraph を組み立てて実行する。

親グラフ: 次に作れる機能を選ぶ → その機能について子グラフを実行 → また選ぶ …
子グラフ: 機能ごとに features.yaml の graph: で選んだ graphs/<名前>.yaml（省略時は standard）
"""
import json
import operator
import os
import threading
import time
from pathlib import Path
from typing import Annotated, TypedDict

import yaml
from langgraph.graph import END, START, StateGraph

import nodes as node_impl

ROOT = Path(__file__).parent
GRAPHS_DIR = ROOT / "graphs"
SETTINGS_FILE = ROOT / "settings.yaml"
DEFAULT_GRAPH = "standard"
FEATURES_FILE = ROOT / "features.yaml"
BRIEF_FILE = ROOT / "brief.md"
RUNS_DIR = ROOT / "runs"
FEATURE_STATUS_FILE = RUNS_DIR / "features_status.json"

# 機能の状態
TODO, WORKING, DONE, GAVE_UP, WAITING = "未着手", "作成中", "完了", "断念", "待ち"


class State(TypedDict, total=False):
    """子グラフ（1機能を作る工程）の状態"""
    log: Annotated[list[str], operator.add]
    attempts: int
    route: str
    feature_id: str
    brief: str
    spec: str
    spec_feedback: str    # 仕様レビューの指摘（NGのとき）
    spec_rounds: int      # 仕様レビューの回数
    test_output: str
    cost: Annotated[float, operator.add]


class ProjectState(TypedDict, total=False):
    """親グラフ（プロジェクト全体）の状態"""
    current: str
    route: str
    only: str                                   # 指定時はこの機能だけ作る
    ran: Annotated[list[str], operator.add]     # 今回の実行で作った機能


# ---- 実行状況（ビューアが読む） ----
_lock = threading.Lock()
STATUS = {"status": "idle", "current": None, "parent_current": None, "feature": None,
          "graph": None, "visits": {}, "events": [], "taken": [], "cost": 0.0}


def _update(**kw):
    with _lock:
        STATUS.update(kw)


def _event(node, phase, msg=""):
    with _lock:
        STATUS["events"].append({"t": time.strftime("%H:%M:%S"), "feature": STATUS.get("feature"),
                                 "node": node, "phase": phase, "msg": msg})


def status_snapshot():
    with _lock:
        return json.loads(json.dumps(STATUS))


# ---- 定義と機能の状態の読み書き ----
def load_settings():
    cfg = yaml.safe_load(SETTINGS_FILE.read_text(encoding="utf-8")) or {}
    if os.environ.get("GRAPH_MODE"):  # 動作確認用: GRAPH_MODE=mock で一時的にダミー動作
        cfg["mode"] = os.environ["GRAPH_MODE"]
    return cfg


def list_graphs():
    return sorted(p.stem for p in GRAPHS_DIR.glob("*.yaml"))


def load_graph(name):
    path = GRAPHS_DIR / f"{name}.yaml"
    if not path.exists():
        raise ValueError(f"子グラフ graphs/{name}.yaml がありません（ある子グラフ: {', '.join(list_graphs())}）")
    return yaml.safe_load(path.read_text(encoding="utf-8"))


def load_features():
    return yaml.safe_load(FEATURES_FILE.read_text(encoding="utf-8"))["features"]


def load_feature_status():
    if FEATURE_STATUS_FILE.exists():
        return json.loads(FEATURE_STATUS_FILE.read_text(encoding="utf-8"))
    return {}


def save_feature_status(st):
    RUNS_DIR.mkdir(exist_ok=True)
    FEATURE_STATUS_FILE.write_text(json.dumps(st, ensure_ascii=False, indent=2), encoding="utf-8")


def features_view():
    """ビューア用: 各機能の定義＋状態（前提が未完成なら「待ち」）"""
    st = load_feature_status()
    out = []
    for f in load_features():
        s = st.get(f["id"], {})
        status = s.get("status", TODO)
        deps = f.get("depends_on", [])
        if status == TODO and any(st.get(d, {}).get("status") != DONE for d in deps):
            status = WAITING
        out.append({"id": f["id"], "title": f.get("title", f["id"]), "depends_on": deps,
                    "graph": f.get("graph", DEFAULT_GRAPH),
                    "status": status, "cost": s.get("cost", 0.0),
                    "attempts": s.get("attempts", 0), "spec_rounds": s.get("spec_rounds", 0),
                    "runs": s.get("runs", 0),
                    "finished": s.get("finished", "")})
    return out


# ---- 子グラフ（1機能を作る工程） ----
def _target(name):
    return END if name == "END" else name


def build(gdef, cfg):
    g = StateGraph(State)

    for nid, meta in gdef["nodes"].items():
        impl = meta.get("use", nid)  # use: で別名の処理を使い回せる
        fn = node_impl.REGISTRY.get(impl) or node_impl.generic(nid, meta.get("label", nid))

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


# ---- 親グラフ（機能を順番に作る） ----
PARENT_META = {
    "pick": {"label": "次の機能を選ぶ", "kind": "auto"},
    "build_feature": {"label": "機能を作る（工程を実行）", "kind": "claude"},
}


def _pick(state):
    with _lock:
        STATUS["parent_current"] = "pick"
    st = load_feature_status()
    done = lambda fid: st.get(fid, {}).get("status") == DONE  # noqa: E731
    for f in load_features():
        fid = f["id"]
        if state.get("only") and fid != state["only"]:
            continue
        if fid in state.get("ran", []) or st.get(fid, {}).get("status") in (DONE, GAVE_UP):
            continue
        if all(done(d) for d in f.get("depends_on", [])):
            return {"route": "次へ", "current": fid}
    return {"route": "終了", "current": ""}


def _make_build_feature(cfg):
    common = BRIEF_FILE.read_text(encoding="utf-8")
    children = {}  # 子グラフ名 -> コンパイル済みグラフ（同じ実行内で使い回す）

    def build_feature(state):
        fid = state["current"]
        f = next(x for x in load_features() if x["id"] == fid)
        gname = f.get("graph", DEFAULT_GRAPH)
        if gname not in children:
            children[gname] = build(load_graph(gname), cfg)
        child = children[gname]
        with _lock:
            st = load_feature_status()
            st.setdefault(fid, {})["status"] = WORKING
            save_feature_status(st)
            STATUS.update(parent_current="build_feature", feature=fid, graph=gname,
                          visits={}, taken=[])
        _event("-", "feature", f"▶ 機能「{f.get('title', fid)}」の作成を開始（子グラフ: {gname}）")

        brief = (f"{common}\n\n## 今回作る機能: {f.get('title', fid)}（id: {fid}）\n"
                 f"{f.get('brief', '')}\n"
                 "既存の機能を壊さないこと。この機能のテストは tests/" + fid + ".test.mjs に書くこと。")
        final = child.invoke({"log": [], "attempts": 0, "cost": 0.0,
                              "feature_id": fid, "brief": brief})

        ok = final.get("route") == "合格"
        with _lock:
            st = load_feature_status()
            s = st.setdefault(fid, {})
            s.update(status=DONE if ok else GAVE_UP,
                     cost=round(s.get("cost", 0.0) + final.get("cost", 0.0), 4),
                     attempts=final.get("attempts", 0), spec_rounds=final.get("spec_rounds", 0),
                     graph=gname, runs=s.get("runs", 0) + 1,
                     finished=time.strftime("%Y-%m-%d %H:%M:%S"))
            save_feature_status(st)
        _event("-", "feature", f"■ 機能「{f.get('title', fid)}」: {DONE if ok else GAVE_UP}")
        return {"ran": [fid]}

    return build_feature


def build_project(cfg):
    g = StateGraph(ProjectState)
    g.add_node("pick", _pick)
    g.add_node("build_feature", _make_build_feature(cfg))
    g.add_edge(START, "pick")
    g.add_conditional_edges("pick", lambda s: s["route"], {"次へ": "build_feature", "終了": END})
    g.add_edge("build_feature", "pick")
    return g.compile()


# ---- 図（コンパイル済みグラフから生成） ----
def to_mermaid(app, meta):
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
            lines.append(f"  {e.source} -. {e.data or ''} .-> {e.target}")
        else:
            lines.append(f"  {e.source} --> {e.target}")
    return "\n".join(lines)


def graph_info():
    cfg = load_settings()
    graphs, errors = {}, {}
    for name in list_graphs():
        try:
            gdef = load_graph(name)
            graphs[name] = {"label": gdef.get("label", name), "nodes": gdef["nodes"],
                            "mermaid": to_mermaid(build(gdef, cfg), gdef["nodes"])}
        except Exception as ex:  # noqa: BLE001  1つ壊れていても他は表示する
            errors[name] = f"graphs/{name}.yaml の読み込みに失敗: {ex}"
    return {"name": cfg.get("name", ""), "default_graph": DEFAULT_GRAPH,
            "graphs": graphs, "graph_errors": errors,
            "parent_mermaid": to_mermaid(build_project(cfg), PARENT_META),
            "parent_nodes": PARENT_META, "mode": cfg.get("mode", "mock")}


# ---- 実行 ----
def run(only=None):
    cfg = load_settings()
    app = build_project(cfg)
    _update(status="running", current=None, parent_current=None, feature=None, graph=None,
            visits={}, events=[], taken=[], cost=0.0, mode=cfg.get("mode", "mock"),
            started=time.strftime("%Y-%m-%d %H:%M:%S"))
    try:
        final = app.invoke({"only": only or "", "ran": []}, {"recursion_limit": 200})
        _update(status="done", current=None, parent_current=None, ran=final.get("ran", []))
    except Exception as ex:  # noqa: BLE001
        _event(STATUS.get("current") or "-", "error", repr(ex))
        _update(status="error")
        with _lock:  # 作成中のまま止まった機能は未着手に戻す
            st = load_feature_status()
            for s in st.values():
                if s.get("status") == WORKING:
                    s["status"] = TODO
            save_feature_status(st)
    RUNS_DIR.mkdir(exist_ok=True)
    (RUNS_DIR / "last_run.json").write_text(
        json.dumps(status_snapshot(), ensure_ascii=False, indent=2), encoding="utf-8")


def run_async(only=None):
    if STATUS["status"] == "running":
        return False
    threading.Thread(target=run, args=(only,), daemon=True).start()
    return True


def reset(fid=None):
    """機能の状態を未着手に戻す（fid 省略時は全部）。作ったコードは消さない。"""
    if STATUS["status"] == "running":
        return False
    with _lock:
        st = load_feature_status()
        if fid:
            st.pop(fid, None)
        else:
            st = {}
        save_feature_status(st)
    return True


if __name__ == "__main__":
    run()
    print(json.dumps(features_view(), ensure_ascii=False, indent=2))
