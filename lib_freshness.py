# -*- coding: utf-8 -*-
"""lib/ の版ズレを見つけて読み直す（全ページの先頭で呼ぶ）。

Streamlit Cloud は push で pages/ を読み直しても、すでに import 済みの lib/ を
載せ替えないことがある。画面は新しいのに中の処理だけ古いまま動き、本番の更新の
途中で落ちる。
  実例: 2026-12-13 入荷登録 artc7588。消したはずの lib/yahoo_scope を古い
  runner が読みに行き、NE・楽天を更新したあと Yahoo の段で ImportError。
  結果の表も消え、どこまで入ったか画面から分からなくなった。

見方: このモジュールを読み込んだ時刻（＝このプロセスで lib/ を初めて読む直前。
全ページが lib より先にこれを呼ぶことは tests/test_lib_freshness.py で確かめる）より
後にファイルが書き換わった lib モジュール、またはファイルが消えた lib モジュールが
1つでもあれば「古い」。そのときは lib.* を sys.modules から外し、
ページのこの後の import で今のファイルから読み直させる。

このファイル自体は lib/ の外に置く（外す側が外されないように）。
このファイルを書き換えたときだけは、Streamlit Cloud で Reboot が要る。
"""
import importlib
import os
import sys
import time

_baseline = time.time()


def _is_lib(name: str) -> bool:
    return name == "lib" or name.startswith("lib.")


def stale_modules() -> list:
    """読み込んだ後に書き換わった（または消えた）lib モジュールの名前。"""
    out = []
    for name, mod in list(sys.modules.items()):
        if not _is_lib(name):
            continue
        path = getattr(mod, "__file__", None)
        if not path:          # 名前空間パッケージ（lib 自体）はファイルを持たない
            continue
        try:
            if os.path.getmtime(path) > _baseline:
                out.append(name)
        except OSError:       # ファイルが消えた＝古い版の名残
            out.append(name)
    return sorted(out)


def refresh() -> list:
    """古い lib があれば lib.* を全部外して読み直させる。外した理由の名前を返す。"""
    global _baseline
    names = stale_modules()
    if not names:
        return []
    now = time.time()
    for name in [n for n in list(sys.modules) if _is_lib(n)]:
        sys.modules.pop(name, None)
    importlib.invalidate_caches()
    _baseline = now
    return names
