"""各ノード（工程）の中身。

settings.mode が "claude" のとき、実装は Claude Agent SDK、テストは実際の node --test。
"mock" のときはすべてダミー動作（お金がかからない）。
graph.yaml にあってここに無いノードは generic() が動きます。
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

    emit = cfg["emit"]
    result = {"cost": 0.0, "text": "", "error": False}

    async def go():
        opts = ClaudeAgentOptions(
            cwd=str(GAME_DIR),
            model=cfg.get("model", "claude-sonnet-5-5"),
            tools=SAFE_TOOLS,          # Claude が使えるツールをこれだけに限定
            allowed_tools=SAFE_TOOLS,  # これらは確認なしで使ってよい
            disallowed_tools=["Bash", "WebFetch", "WebSearch"],  # 念のため明示的に禁止
            permission_mode="acceptEdits",
            max_turns=cfg.get("max_turns", 30),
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
                        kind = "拒否" if name not in SAFE_TOOLS else "エラー"
                        emit(f"⛔ {name} は{kind}されました: {detail}")
            elif isinstance(m, ResultMessage):
                result["cost"] = m.total_cost_usd or 0.0
                result["error"] = m.is_error

    anyio.run(go)
    summary = result["text"].splitlines()[0][:80] if result["text"] else ""
    status = "失敗" if result["error"] else "完了"
    return {"cost": result["cost"],
            "log": [f"実装: {n}回目 {status}（${result['cost']:.3f}） {summary}"]}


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


REGISTRY = {"plan": plan, "spec": spec, "implement": implement,
            "test": test, "review": review}
