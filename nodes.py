"""各ノード（工程）の中身。

settings.yaml の mode が "claude" のとき、Claude Agent SDK で作業し、テストは実際の node --test。
"mock" のときはすべてダミー動作（お金がかからない）。
子グラフ（graphs/*.yaml）にあって REGISTRY に無いノードは generic() が動きます。
"""
import re
import subprocess
import time
from pathlib import Path

import anyio
from claude_agent_sdk import (AssistantMessage, ClaudeAgentOptions, ResultMessage,
                              TextBlock, ToolResultBlock, ToolUseBlock, UserMessage, query)

ROOT = Path(__file__).parent
GAME_DIR = ROOT / "game"
BRIEF = ROOT / "brief.md"
SAFE_TOOLS = ["Read", "Write", "Edit", "Glob", "Grep"]

CONVENTIONS = """\
## ファイル構成（必ず守る）
- index.html  : ゲーム本体。ブラウザで直接開いて遊べること。logic.js を <script type="module"> で読み込む
- logic.js    : 描画に依存しない純粋なゲームロジック（当たり判定、移動、スコア、難易度など）を ES module で export
- logic.test.mjs : 基本ロジックのテスト。Node の組み込み `node:test` と `node:assert` だけを使う
- tests/<機能id>.test.mjs : 機能ごとのテスト（同じく node:test のみ）
- ロジックが大きくなったら、別の .js モジュールに分けてもよい（描画に依存しない部分はテストできる形に）
外部ライブラリやビルド手順は使わない。テストは `node --test` で、全機能分がまとめて実行される。
"""


def _mock(cfg):
    return cfg.get("mode", "mock") != "claude"


def _wait(cfg):
    time.sleep(cfg.get("step_seconds", 1.0))


def plan(state, cfg):
    _wait(cfg)
    return {"log": ["企画: 方向性を承認（ダミー：自動承認）"]}


def spec(state, cfg):
    # 今は企画（機能の企画があればそれ、無ければ brief.md）＋ファイル規約をそのまま仕様にする。
    # 後で Claude に詳細化させる予定
    _wait(cfg)
    brief = state.get("brief") or BRIEF.read_text(encoding="utf-8")
    src = f"機能 {state['feature_id']} の企画" if state.get("feature_id") else "brief.md"
    return {"spec": brief + "\n\n" + CONVENTIONS, "log": [f"仕様化: {src} から仕様を作成"]}


def implement(state, cfg):
    n = state.get("attempts", 0) + 1
    if _mock(cfg):
        _wait(cfg)
        return {"log": [f"実装: {n}回目の実装（ダミー）"]}

    GAME_DIR.mkdir(exist_ok=True)
    prompt = ("あなたはゲーム開発者です。カレントディレクトリのゲームに、下記の内容を実装してください。"
              f"\n\n{state.get('spec', '')}")
    if state.get("test_output"):
        prompt += ("\n\n## 前回のテスト結果（失敗）\n以下を読んで原因を直してください。"
                   f"\n```\n{state['test_output']}\n```")
    else:
        prompt += "\n\n既存のファイルがあれば読んでから、足りない部分を作ってください。"

    result = _run_claude(prompt, cfg, tools=SAFE_TOOLS, max_turns=cfg.get("max_turns", 30))
    summary = result["text"].splitlines()[0][:80] if result["text"] else ""
    status = "失敗" if result["error"] else "完了"
    return {"cost": result["cost"],
            "log": [f"実装: {n}回目 {status}（${result['cost']:.3f}） {summary}"]}


READ_ONLY_TOOLS = ["Read", "Glob", "Grep"]


def spec_claude(state, cfg):
    """Claude が企画から仕様を書く。仕様レビューの指摘があれば反映して書き直す。"""
    rounds = state.get("spec_rounds", 0)
    feedback = state.get("spec_feedback", "")
    if _mock(cfg):
        _wait(cfg)
        note = "（指摘を反映）" if feedback else ""
        return {"spec": (state.get("brief") or "") + "\n\n" + CONVENTIONS,
                "log": [f"仕様化: Claudeが仕様を作成{note}（ダミー）"]}

    GAME_DIR.mkdir(exist_ok=True)
    prompt = ("あなたはゲームの仕様担当です。下の企画を読み、実装担当がそのまま作業できる具体的な仕様を書いてください。"
              "カレントディレクトリの既存コードを読んで、今の作りと矛盾しないようにしてください。"
              "コードは書かないこと。最後のメッセージに仕様の全文だけを Markdown で出力すること。"
              "仕様には『変更・追加するファイル』『画面と操作』『ロジックの関数（名前・引数・戻り値）』"
              "『テストする内容』を必ず含めること。\n\n"
              f"## 企画\n{state.get('brief', '')}\n\n{CONVENTIONS}")
    if feedback:
        prompt += (f"\n\n## 前回の仕様\n{state.get('spec', '')}\n\n"
                   f"## レビューでの指摘（すべて反映すること）\n{feedback}")
    r = _run_claude(prompt, cfg, tools=READ_ONLY_TOOLS, max_turns=15)
    spec_text = r["text"] or state.get("spec", "")
    note = f"{rounds + 1}回目（指摘を反映）" if feedback else "1回目"
    return {"spec": spec_text + "\n\n" + CONVENTIONS, "cost": r["cost"],
            "log": [f"仕様化: Claudeが仕様を作成 {note}（${r['cost']:.3f}）"]}


def review_spec(state, cfg):
    """Claude が仕様をレビューし、OK / NG（指摘つき）を返す。NG が続いたら断念。"""
    rounds = state.get("spec_rounds", 0) + 1
    max_rounds = cfg.get("max_spec_rounds", 3)

    if _mock(cfg):
        _wait(cfg)
        ok = rounds > cfg.get("mock_spec_ng_times", 0)
        verdict, comments, cost = ("OK", "", 0.0) if ok else ("NG", "（ダミーの指摘）操作説明が不足", 0.0)
    else:
        prompt = ("あなたは厳しめのレビュー担当です。下の仕様が、企画を満たし、実装担当が迷わず作業でき、"
                  "テストで確認できる内容になっているかをレビューしてください。必要ならカレントディレクトリの既存コードを読んでください。\n"
                  "最後のメッセージの1行目は必ず『判定: OK』か『判定: NG』のどちらかにしてください。"
                  "NG の場合は2行目以降に、直すべき点を箇条書きで具体的に書いてください。"
                  "細かい好みの問題だけなら OK にしてください。\n\n"
                  f"## 企画\n{state.get('brief', '')}\n\n## 仕様\n{state.get('spec', '')}")
        r = _run_claude(prompt, cfg, tools=READ_ONLY_TOOLS, max_turns=10)
        cost = r["cost"]
        m = re.search(r"判定[:：]\s*(OK|NG)", r["text"], re.I)
        verdict = m.group(1).upper() if m else "NG"
        comments = r["text"].split("\n", 1)[1].strip() if "\n" in r["text"] else ""
        if not m:
            comments = "（判定行が読み取れなかったため NG 扱い）\n" + r["text"]

    if verdict == "OK":
        route, msg = "OK", "OK"
    elif rounds >= max_rounds:
        route, msg = "断念", f"{rounds}回NGが続いたので打ち切り"
    else:
        route, msg = "NG", "NG → 仕様化に戻す"
    first = comments.splitlines()[0][:60] if comments else ""
    return {"spec_rounds": rounds, "route": route, "spec_feedback": comments if verdict == "NG" else "",
            "cost": cost,
            "log": [f"仕様レビュー: {rounds}回目 {msg}" + (f"（${cost:.3f}）" if cost else "")
                    + (f" 指摘: {first}" if verdict == "NG" and first else "")]}


def _run_claude(prompt, cfg, tools, max_turns):
    """Claude Agent SDK を呼び、最後のテキスト・費用・エラー有無を返す。進捗は cfg['emit'] へ。"""
    emit = cfg["emit"]
    result = {"cost": 0.0, "text": "", "error": False}

    async def go():
        opts = ClaudeAgentOptions(
            cwd=str(GAME_DIR),
            model=cfg.get("model", "claude-sonnet-5-5"),
            tools=tools,               # Claude が使えるツールをこれだけに限定
            allowed_tools=tools,       # これらは確認なしで使ってよい
            disallowed_tools=["Bash", "WebFetch", "WebSearch"],  # 念のため明示的に禁止
            permission_mode="acceptEdits",
            max_turns=max_turns,
            max_budget_usd=cfg.get("max_budget_usd", 1.0),
        )
        names = {}  # tool_use_id -> ツール名
        async for m in query(prompt=prompt, options=opts):
            if isinstance(m, AssistantMessage):
                for b in m.content:
                    if isinstance(b, ToolUseBlock):
                        names[b.id] = b.name
                        target = b.input.get("file_path") or b.input.get("pattern") or ""
                        emit(f"Claude: {b.name} {Path(target).name if target else ''}")
                    elif isinstance(b, TextBlock) and b.text.strip():
                        result["text"] = b.text.strip()
            elif isinstance(m, UserMessage) and isinstance(m.content, list):
                for b in m.content:
                    if isinstance(b, ToolResultBlock) and b.is_error:
                        name = names.get(b.tool_use_id, "?")
                        detail = str(b.content)[:80].replace("\n", " ")
                        kind = "拒否" if name not in tools else "エラー"
                        emit(f"⛔ {name} は{kind}されました: {detail}")
            elif isinstance(m, ResultMessage):
                result["cost"] = m.total_cost_usd or 0.0
                result["error"] = m.is_error

    anyio.run(go)
    return result


def test(state, cfg):
    attempts = state.get("attempts", 0) + 1
    max_retries = cfg.get("max_retries", 3)

    if _mock(cfg):
        _wait(cfg)
        ok = attempts > cfg.get("mock_fail_times", 0)
        output = "" if ok else "（ダミーの失敗）"
    else:
        try:
            # 判定のため出力形式を TAP に固定（既定の spec 形式は "ℹ tests N" で判定しづらい）
            p = subprocess.run(["node", "--test", "--test-reporter=tap"], cwd=GAME_DIR, capture_output=True,
                               text=True, encoding="utf-8", timeout=120)
            output = (p.stdout + p.stderr)[-3000:]
            m = re.search(r"^# tests (\d+)", output, re.M)
            count = int(m.group(1)) if m else 0
            ok = p.returncode == 0 and count > 0
            if count == 0:
                output += "\n(テストが1件も見つかりませんでした。logic.test.mjs を作ってください)"
        except Exception as ex:  # noqa: BLE001
            ok, output = False, f"テスト実行エラー: {ex}"

    if ok:
        route, msg = "合格", "全テスト合格"
    elif attempts >= max_retries:
        route, msg = "断念", f"{attempts}回失敗したので打ち切り"
    else:
        route, msg = "不合格", f"{attempts}回目: テスト失敗"
    return {"attempts": attempts, "route": route, "test_output": "" if ok else output,
            "log": [f"テスト: {msg}"]}


def review(state, cfg):
    _wait(cfg)
    return {"log": ["レビュー: 問題なし（ダミー）"]}


def generic(name, label):
    def run(state, cfg):
        _wait(cfg)
        return {"log": [f"{label}: 実行（中身は未実装）"]}
    return run


# 子グラフの YAML で use: に書ける処理の一覧（use 省略時はノード名で探す）
REGISTRY = {"plan": plan, "spec": spec, "spec_claude": spec_claude, "review_spec": review_spec,
            "implement": implement, "test": test, "review": review}
