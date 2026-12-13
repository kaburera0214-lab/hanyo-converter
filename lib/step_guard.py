# -*- coding: utf-8 -*-
"""本番反映の段（ステップ）を1つずつ守る。

入荷登録（lib/receiving/runner.py）と価格改定（lib/pricing/apply.py）は、
NE → 楽天 → Yahoo の順に段を進め、段ごとの結果を表で返す。段の中で想定外の例外が
起きると、これまでは実行全体が止まり、**先に済んだ段の結果まで消えて**いた。
  実例: 2026-12-13 入荷登録 artc7588。NE・楽天は更新済みなのに、最後の Yahoo の段の
  ImportError で表が「失敗1件」だけになり、どこまで入ったか画面から分からなかった。

run_step で段を包むと、落ちた段だけ「失敗」として記録し、その段の tasks を
failed（＝「失敗した処理だけ再実行」の控え）に入れて、次の段へ進む。
反映する値はどれも「この値にする」なので、同じ tasks を送り直しても二重には効かない。
"""


def _target(payload):
    try:
        return f"{len(payload)}件"
    except TypeError:
        return "-"


def run_step(step, key, payload, results, failed, fn):
    """fn() を実行する。想定外の例外は step の失敗として results に残し、続行する。"""
    if not payload:
        return
    try:
        fn()
    except Exception as e:  # noqa: BLE001（どの例外でも先の段の結果を消さない）
        results.append({
            "ステップ": step, "対象": _target(payload), "状態": "失敗",
            "メッセージ": f"想定外のエラーでこの段が止まりました（{type(e).__name__}: {e}）。"
                          "この段は「失敗した処理だけ再実行」でやり直せます。"
                          "ほかの段の結果は、この表のとおりです。"})
        failed[key] = payload
