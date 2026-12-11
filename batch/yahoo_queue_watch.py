#!/usr/bin/env python
# -*- coding: utf-8 -*-
"""
日次バッチ: Yahoo配送グループが本当に反映されたかを確認する。

入荷登録は配送グループを uploadItemFile（項目指定）で送るが、**反映は非同期**なので
「送った」＝「反映された」ではない。送った分は Drive のキュー（反映確認待ち）に
控えてあるので、ここで getItem を読み、あるべき配送グループNoになっていれば
キューから外す。残ったものが本当の未反映。

判定:
  キューが空                        → OK
  今回の点検で全部が一致して外れた  → OK
  残ったが最古が STALE_DAYS 未満    → OK（件数は出す）
  残って最古が STALE_DAYS 以上      → 異常終了（GitHub Actionsを失敗させ、監視を赤にする）
  現在値を読めなかった              → 「反映済み」に丸めず未確認のまま残す

NEの商品区分が受注発注の商品はYahooで売らない運用なので（正本 lib/yahoo_scope.py）、
キューに残っていても確認せず、理由 juchu_hacchu でアーカイブへ外す。区分は週次の
商品マスタ（master_auto_*）から読む。読めなければ外さない（推測で対象外に丸めない）。

ここが失敗するのは処理エラーではなく「Yahooへ反映されないまま放置されている」の意味。
主な原因は、商品がYahoo未登録、プロダクトカテゴリ未設定などでアップロードが弾かれること。

必要な環境変数（GitHub Secrets / ローカルのenv）:
  GOOGLE_REFRESH_TOKEN / GOOGLE_CLIENT_ID / GOOGLE_CLIENT_SECRET  … Drive認証
  YAHOO_CLIENT_ID / YAHOO_CLIENT_SECRET / YAHOO_SELLER_ID         … Yahoo認証
  PRODUCT_MASTER_FOLDER_ID                                        … キューCSVのフォルダ
  CHATWORK_API_TOKEN（任意）                                      … 未反映アラート
  APP_URL（任意）                                                 … 入荷登録画面へのリンク
"""
import os
import sys

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
sys.path.insert(0, ROOT)

from batch import st_shim                          # noqa: E402
st_shim.install()                                  # libのimportより前に差し替える

from lib import mall_routes, master_store, yahoo_scope  # noqa: E402
from lib.pricing import masters                    # noqa: E402
from lib.receiving import yahoo_queue as yq        # noqa: E402
from lib.yahoo_api import items as yitems          # noqa: E402

TAG = "[yahoo_queue_watch]"


def _alert(body):
    try:
        from lib.notify import chatwork
        if chatwork.is_configured():
            chatwork.create_task(body, limit_days=1, audience=chatwork.ADMIN)
    except Exception as e:  # noqa: BLE001（通知の失敗で判定結果を隠さない）
        print(f"{TAG} WARN: Chatwork通知に失敗: {e}", file=sys.stderr, flush=True)


def _group_no(folder):
    settings = masters.load_settings(folder)
    mall_routes.seed_yahoo_group_no(settings)      # 未設定なら確定値で補う（保存はしない）
    return {bin_name: str(settings.get(key, "")).strip()
            for bin_name, key in mall_routes.YAHOO_GROUP_SETTING_KEY.items()}


def _reflected_codes(df, group_no):
    """反映が確認できたコードと、確認できなかった行の説明を返す。"""
    current = yitems.get_item_status(list(df["code"]))
    done, pending = [], []
    for _, row in df.iterrows():
        code = str(row["code"]).strip()
        want = yq.expected_no(row, group_no)
        info = current.get(code) or {"state": yitems.STATE_ERROR, "postage_set": None}
        reflected = (info["state"] == yitems.STATE_OK and want
                     and str(info["postage_set"]).strip() == want)
        if reflected:
            done.append(code)
        elif info["state"] == yitems.STATE_NOT_FOUND:
            pending.append(f"{code}: Yahoo未登録（商品を登録するまで反映できません）")
        elif info["state"] != yitems.STATE_OK:
            # 読めなかった理由をそのまま出す（2026-12-09: Secrets 未設定が
            # 「現在値を読めず」だけで9日間出続け、原因が分からなかった）
            why = (info.get("message") or "").strip()[:200]
            pending.append(f"{code}: 現在値を読めず未確認（{why or '理由不明'}）")
        else:
            pending.append(f"{code}: 現在No.{info['postage_set'] or '未設定'} "
                           f"/ あるべきNo.{want or '不明'}")
    return done, pending


def _drop_not_sold_on_yahoo(df, folder):
    """受注発注（Yahooで売らない）をキューから外し、残りを返す。"""
    master, meta = master_store.load_master()
    kubun = yahoo_scope.goods_type_map(master)
    if not kubun:
        print(f"{TAG} WARN: 商品マスタから商品区分を読めないため、受注発注の除外はしません（{meta}）",
              file=sys.stderr, flush=True)
        return df
    codes = [str(c).strip() for c in df["code"] if yahoo_scope.not_sold_on_yahoo(c, kubun)]
    if not codes:
        return df
    n = yq.resolve_delivery(codes, folder, reason="juchu_hacchu")
    print(f"{TAG} {yahoo_scope.REASON}: {n}件をキューから外しました（{'、'.join(codes[:10])}）",
          flush=True)
    return yq.load_delivery(folder)


def alert_today(age, stale_days=None):
    """滞留の通知を出す日か。しきい値に達した日と、そこから7日ごとだけ。

    毎日出すと同じ件の通知が日ごとに1件ずつ増え、業務デスクに9件並んだ（2026-12-09）。
    出さない日もワークフローは失敗させるので、稼働監視の赤は毎日残る（黙らない）。
    """
    stale_days = yq.STALE_DAYS if stale_days is None else stale_days
    return age >= stale_days and (age - stale_days) % 7 == 0


def main():
    folder = master_store.folder_id()
    df = yq.load_delivery(folder)
    print(f"{TAG} folder={folder} pending={len(df)}", flush=True)
    if len(df) == 0:
        print(f"{TAG} OK: 反映確認待ちなし", flush=True)
        return 0

    app_url = (os.environ.get("APP_URL") or "").strip()
    link = f"\n画面: {app_url}" if app_url else ""

    from lib.yahoo_api import client as yclient
    if not yclient.is_configured() or not yclient.seller_id():
        # 設定が無いと全件「読めず」になり、未反映と見分けがつかない。処理の失敗として落とす
        raise RuntimeError("GitHub の Secrets に YAHOO_CLIENT_ID / YAHOO_CLIENT_SECRET / "
                           "YAHOO_SELLER_ID のどれかが登録されていません（Yahooの現在値を読めません）")

    df = _drop_not_sold_on_yahoo(df, folder)
    if len(df) == 0:
        print(f"{TAG} OK: 反映確認待ちなし", flush=True)
        return 0

    done, pending = _reflected_codes(df, _group_no(folder))
    if done:
        n = yq.resolve_delivery(done, folder)
        print(f"{TAG} 反映を確認: {n}件（{'、'.join(done[:10])}）", flush=True)
        df = yq.load_delivery(folder)

    if len(df) == 0:
        print(f"{TAG} OK: すべて反映を確認しました", flush=True)
        return 0

    # アップロードは済んでいるのに反映予約が保留のままのことがある
    # （送信直後は ed-00006「反映またはアップロード中」で断られるため）。
    # 未反映が残っているならここで予約し直す。やらないと、送っただけで
    # 店頭に出ないまま何日も残る。
    published, busy, perr = yitems.reserve_publish_retry(attempts=2, wait_seconds=10)
    if published:
        print(f"{TAG} 反映予約を入れ直しました（次回の点検で反映を確認します）", flush=True)
    elif busy:
        print(f"{TAG} Yahooが処理中のため反映予約は見送り（次回に再試行）", flush=True)
    else:
        print(f"{TAG} WARN: 反映予約に失敗: {'／'.join(perr[:3])}", file=sys.stderr, flush=True)

    age = yq.oldest_age_days(df)
    detail = "\n".join(pending[:10])
    if age is None:
        print(f"{TAG} NG: {len(df)}件残っているが追加日時を読めない", file=sys.stderr, flush=True)
        _alert(f"[info][title]Yahoo配送グループ: 滞留期間を判定できません[/title]"
               f"{len(df)}件が未反映ですが、追加日時が読めず期間を判定できません。\n"
               f"{detail}{link}[/info]")
        return 1

    print(f"{TAG} pending={len(df)} oldest={age}日前 threshold={yq.STALE_DAYS}日", flush=True)
    if age >= yq.STALE_DAYS:
        print(f"{TAG} NG: {len(df)}件が最長{age}日間、Yahooへ未反映\n{detail}",
              file=sys.stderr, flush=True)
        _alert(f"[info][title]Yahoo配送グループが{age}日間ずっと未反映です（{len(df)}件）[/title]"
               f"NEと楽天は便種が変わっているのに、Yahooの送料設定だけ旧のままです。\n"
               f"下の内訳を見てください（番号違い＝アップロードが弾かれた可能性・"
               f"未登録・読めず＝点検側の問題）。\n{detail}{link}[/info]")
        return 1

    print(f"{TAG} OK: {len(df)}件が反映待ち（最古{age}日前・しきい値{yq.STALE_DAYS}日未満）",
          flush=True)
    return 0


if __name__ == "__main__":
    try:
        sys.exit(main())
    except Exception as e:  # noqa: BLE001
        print(f"{TAG} FAILED: {e}", file=sys.stderr, flush=True)
        _alert(f"[info][title]Yahoo配送グループの点検が失敗しました[/title]"
               f"{e}\nキューを確認できていないので、未反映でも気づけない状態です。[/info]")
        sys.exit(1)
