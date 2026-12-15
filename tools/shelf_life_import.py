# -*- coding: utf-8 -*-
"""
旧「賞味期限管理」スプレッドシートの記録を、入荷登録の賞味期限機能（Drive上のCSV）へ1回だけ取り込む。

  python tools/shelf_life_import.py <入荷チェック.csv> <賞味期限チェック.csv>           # 確認だけ
  python tools/shelf_life_import.py <入荷チェック.csv> <賞味期限チェック.csv> --write   # Driveへ追記

CSVはシートの各タブを「CSVでダウンロード」したもの（列: 入荷日,発注番号,商品,数量,賞味期限…／
チェック日,商品,数量,期限…）。シートのURLはこのリポジトリ（公開）に書かない。
区分は旧シートの値ではなく今の決まり（lib/receiving/shelf_life.py）で付け直し、
食い違ったものは備考に旧シートの区分を残す。既にDriveに記録があるときは二重取込を防ぐため止まる。
"""
import argparse
import datetime as dt
import os
import sys

import pandas as pd

sys.path.insert(0, os.path.join(os.path.dirname(__file__), ".."))

from lib.receiving import shelf_life as sl  # noqa: E402

def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("arrivals_csv")
    ap.add_argument("checks_csv")
    ap.add_argument("--write", action="store_true")
    a = ap.parse_args()
    arr, chk = sl.import_rows(pd.read_csv(a.arrivals_csv, dtype=str),
                              pd.read_csv(a.checks_csv, dtype=str))
    print(f"入荷記録 {len(arr)}件 / チェック {len(chk)}行"
          f"（{len({r['チェックID'] for r in chk})}回分）")
    diff = [r for r in chk if "旧シートの区分" in r["備考"]]
    print(f"区分が旧シートと違う行: {len(diff)}")
    for r in diff:
        print("  ", r["チェック日"], r["商品コード"], r["賞味期限"], "→", r["区分"], "|", r["備考"])
    if not a.write:
        print("（確認だけ。--write でDriveへ追記）")
        return
    import streamlit as st
    store = sl.DriveStore(st.secrets.get("PRODUCT_MASTER_FOLDER_ID")
                          or __import__("lib.master_store", fromlist=["x"]).DEFAULT_FOLDER)
    for name, cols in ((sl.ARRIVALS_FILE, sl.ARRIVAL_COLUMNS), (sl.CHECKS_FILE, sl.CHECK_COLUMNS)):
        if not sl.read_csv(store, name, cols).empty:
            sys.exit(f"{name} には既に記録があります。二重取込を防ぐため止めました。")
    sl.append_rows(store, sl.ARRIVALS_FILE, sl.ARRIVAL_COLUMNS, arr)
    sl.append_rows(store, sl.CHECKS_FILE, sl.CHECK_COLUMNS, chk)
    back_a = sl.read_csv(store, sl.ARRIVALS_FILE, sl.ARRIVAL_COLUMNS)
    back_c = sl.read_csv(store, sl.CHECKS_FILE, sl.CHECK_COLUMNS)
    print(f"Driveへ書いて読み戻し: 入荷 {len(back_a)}件 / チェック {len(back_c)}行"
          f"（{dt.datetime.now():%Y-%m-%d %H:%M}）")
    if len(back_a) != len(arr) or len(back_c) != len(chk):
        sys.exit("読み戻した件数が合いません")


if __name__ == "__main__":
    main()
