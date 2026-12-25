# -*- coding: utf-8 -*-
"""
入荷登録の実行オーケストレーション（NE→楽天の順にAPIを呼ぶ）。

順序の意図: NE（ロケーション＝現場の入荷作業に必須）を最優先。モール系は後段で、
失敗しても入荷作業自体は止まらない。各ステップ・各対象を個別にtry/exceptで捕捉し、
「どこまで進んだか」を行単位の結果リストで返す。認証切れ（NEAuthError/RMSAuthError）
は同じステップの以降も必ず失敗するため、そのステップを打ち切って残りをスキップ記録する。

tasks（page 21 が組み立てる）:
  ne_main:          [{syohin_code, location, org1}]      … NE一括更新①（全行・1回のupload）
  ne_price:         [{syohin_code, baika_tnk}]           … NE一括更新②（価格再設定行のみ）
  rakuten_delivery: [{商品管理番号, 旧便種, 新便種, group_id}] … 配送方法セットPATCH
  rakuten_price:    [{商品管理番号, sku_prices, 対象コード}]    … 価格PATCH
  yahoo_delivery:   {"rows": [{code, 便種}], "group_no": {便種: No},
                     "group_bins": {No: 便種}}                … 配送グループ（項目指定アップロード）
  open_orders:      [{code, old, new}]                   … もらっている注文の発送方法（決まりは open_orders.py）
  codes_from_ne:    True なら商品コードの存在確認を省く（マスタがNE APIから取ったもののとき）

返り値: (results, failed)
  results: [{ステップ, 対象, 状態(成功/失敗/スキップ), メッセージ}]
  failed:  失敗した分だけの同形式tasks（「失敗した処理だけ再実行」に使う）
"""
from lib.event import rms_api
from lib.ne_api import client as ne_client, goods
from lib.pricing import rakuten_price
from lib.receiving import open_orders as oo, plan as rp
from lib.step_guard import run_step

STEP_NE_MAIN = "① NEロケーション・項目1"
STEP_NE_PRICE = "② NE売価（価格再設定）"
STEP_RAKUTEN_DELIVERY = "③ 楽天 配送方法セット"
STEP_RAKUTEN_PRICE = "④ 楽天 販売価格"
STEP_YAHOO_PRICE = "⑤ Yahoo 販売価格"
STEP_YAHOO_DELIVERY = "⑥ Yahoo 配送グループ"
STEP_OPEN_ORDERS = "⑦ もらっている注文の発送方法"


def _ne_batch(step, rows, results, failed, key, on_step):
    """NE商品マスタの一括更新（upload→キュー完了待ち）。バッチ全体で成功/失敗を記録する。"""
    if not rows:
        return
    target = f"{len(rows)}件（{'、'.join(r['syohin_code'] for r in rows[:5])}"
    target += " …）" if len(rows) > 5 else "）"
    if on_step:
        on_step(f"{step} を更新中…")
    try:
        que_id = goods.upload_goods(rows)
        timeout, interval = goods.wait_policy(len(rows))   # 大量アップは長めに待つ
        ok, message = goods.wait_que(que_id, timeout=timeout, interval=interval)
        if ok:
            results.append({"ステップ": step, "対象": target, "状態": "成功",
                            "メッセージ": f"キュー{que_id} 完了"})
        else:
            results.append({"ステップ": step, "対象": target, "状態": "失敗",
                            "メッセージ": message})
            failed[key] = failed.get(key, []) + rows
    except Exception as e:  # noqa: BLE001
        results.append({"ステップ": step, "対象": target, "状態": "失敗",
                        "メッセージ": str(e)})
        failed[key] = failed.get(key, []) + rows


def _rakuten_each(step, items, results, failed, key, on_step, fn, describe):
    """楽天系: 1商品ずつ実行し、認証切れが出たら残りをスキップ記録して打ち切る。"""
    auth_dead = None
    pending = []
    for i, item in enumerate(items):
        target = describe(item)
        if auth_dead:
            results.append({"ステップ": step, "対象": target, "状態": "スキップ",
                            "メッセージ": "認証切れのため中断"})
            pending.append(item)
            continue
        if on_step:
            on_step(f"{step} {i + 1}/{len(items)}: {target}")
        try:
            fn(item)
            results.append({"ステップ": step, "対象": target, "状態": "成功",
                            "メッセージ": ""})
        except rms_api.RMSAuthError as e:
            auth_dead = str(e)
            results.append({"ステップ": step, "対象": target, "状態": "失敗",
                            "メッセージ": auth_dead})
            pending.append(item)
        except Exception as e:  # noqa: BLE001
            results.append({"ステップ": step, "対象": target, "状態": "失敗",
                            "メッセージ": str(e)})
            pending.append(item)
    if pending:
        failed[key] = pending


def _ne_batch_merged(rows, results, failed, on_step):
    """価格も変わる商品は、ロケーション・項目1と売価を1回の upload にまとめる（2026-12-16 本人採用。NE API の回数を
    1商品あたり 約2.2回 減らす）。結果は今までどおり ①NE本体 ②NE売価 の両方の段に書き、失敗したら両方の段に
    それぞれの行を戻す（「失敗した処理だけ再実行」が今までどおり使える）。"""
    if not rows:
        return
    sub = []
    _ne_batch(STEP_NE_MAIN, rows, sub, {}, "_merged", on_step)
    for r in sub:
        results.append(r)
        results.append({**r, "ステップ": STEP_NE_PRICE})
    if sub and sub[-1]["状態"] != "成功":
        failed["ne_main"] = failed.get("ne_main", []) + [
            {k: v for k, v in r.items() if k != "baika_tnk"} for r in rows]
        failed["ne_price"] = failed.get("ne_price", []) + [
            {"syohin_code": r["syohin_code"], "baika_tnk": r["baika_tnk"]} for r in rows]


def merge_ne_rows(ne_main, ne_price):
    """(本体と売価をまとめた行, 本体だけの行, 売価だけの行)。列の並びは行ごとにそろえる（build_csv の決まり）。"""
    price_by = {str(p["syohin_code"]).strip().lower(): p for p in ne_price}
    main_codes = {str(m["syohin_code"]).strip().lower() for m in ne_main}
    merged, plain = [], []
    for m in ne_main:
        p = price_by.get(str(m["syohin_code"]).strip().lower())
        if p is not None:
            merged.append({**m, "baika_tnk": p["baika_tnk"]})
        else:
            plain.append(m)
    only_price = [p for p in ne_price if str(p["syohin_code"]).strip().lower() not in main_codes]
    return merged, plain, only_price


def execute(tasks, on_step=None):
    """tasks を順に実行する。返り値: (results, failed)。docstring参照。"""
    results = []
    failed = {}

    ne_main = tasks.get("ne_main") or []
    ne_price = tasks.get("ne_price") or []

    # 事前確認: NEに存在する商品か（一致しないと新規登録扱いになり「売価は必須」等でNGになる）。
    # 存在する行はNEの正確な商品コードへ置換し、見つからない商品は明確な失敗として記録する。
    # 商品マスタがNE APIから取ったもの（master_auto_…）なら、商品コードはNEの表記そのままなので
    # 確かめない（codes_from_ne=True）。表記ずれが起きたのは手でアップしたマスタのとき（2026-07-24）。
    # 入荷登録は1商品ずつ実行されることが多く、この確認だけで月に約80回使っていた（2026-12-14）。
    if ne_main and not tasks.get("codes_from_ne"):
        if on_step:
            on_step("NEで商品コードを確認中…")
        try:
            found = goods.find_existing([r["syohin_code"] for r in ne_main])
        except ne_client.NEAuthError:
            found = None            # 認証切れは下の_ne_batchでまとめて扱う
        except Exception:  # noqa: BLE001
            found = None            # 確認に失敗したら従来どおりそのまま送る（誤ブロック回避）
        if found is not None:
            orig_main = list(ne_main)
            ne_main, missing = rp.split_by_existence(ne_main, found)
            ne_price, _ = rp.split_by_existence(ne_price, found)
            if missing:
                miss_set = {str(m).strip().lower() for m in missing}
                for code in missing:
                    results.append({
                        "ステップ": STEP_NE_MAIN, "対象": str(code), "状態": "失敗",
                        "メッセージ": "NEにこの商品コードが見つかりません。"
                        "商品マスタ（Drive）とNEの商品コードが一致しているか、"
                        "NEに登録済みかを確認してください（大文字小文字の違いも確認）。"})
                failed["ne_main"] = [r for r in orig_main
                                     if str(r["syohin_code"]).strip().lower() in miss_set]

    try:
        merged, plain, only_price = merge_ne_rows(ne_main, ne_price)
        run_step(STEP_NE_MAIN, "ne_main", merged, results, failed,
                 lambda: _ne_batch_merged(merged, results, failed, on_step))
        run_step(STEP_NE_MAIN, "ne_main", plain, results, failed,
                 lambda: _ne_batch(STEP_NE_MAIN, plain, results, failed, "ne_main", on_step))
        run_step(STEP_NE_PRICE, "ne_price", only_price, results, failed,
                 lambda: _ne_batch(STEP_NE_PRICE, only_price, results, failed, "ne_price", on_step))
    except ne_client.NEAuthError as e:
        # upload前のトークン読込段階で切れていた場合など（バッチ内でも捕捉するが保険）
        for key, rows in (("ne_main", ne_main), ("ne_price", ne_price)):
            if rows and key not in failed:
                failed[key] = rows
                results.append({"ステップ": "NE更新", "対象": f"{len(rows)}件",
                                "状態": "失敗", "メッセージ": str(e)})

    # 段ごとに run_step で包む。想定外の例外でも、その段だけ失敗にして次の段へ進み、
    # 先に済んだ段の結果を消さない（lib/step_guard.py の実例を参照）。
    rk_dv = tasks.get("rakuten_delivery") or []
    run_step(STEP_RAKUTEN_DELIVERY, "rakuten_delivery", rk_dv, results, failed,
             lambda: _rakuten_each(
                 STEP_RAKUTEN_DELIVERY, rk_dv, results, failed, "rakuten_delivery", on_step,
                 fn=lambda d: rakuten_price.set_shipping_method_group(d["商品管理番号"], d["group_id"]),
                 describe=lambda d: f"{d['商品管理番号']}（{d['旧便種']}→{d['新便種']}）"))

    rk_pr = tasks.get("rakuten_price") or []
    run_step(STEP_RAKUTEN_PRICE, "rakuten_price", rk_pr, results, failed,
             lambda: _rakuten_each(
                 STEP_RAKUTEN_PRICE, rk_pr, results, failed, "rakuten_price", on_step,
                 fn=lambda p: rakuten_price.set_price(p["商品管理番号"], p["sku_prices"]),
                 describe=lambda p: f"{p['商品管理番号']}（{'、'.join(p['対象コード'])}）"))

    y_pr = tasks.get("yahoo_price") or {}
    run_step(STEP_YAHOO_PRICE, "yahoo_price", y_pr, results, failed,
             lambda: _yahoo_prices(y_pr, results, failed, on_step))
    y_dv = tasks.get("yahoo_delivery") or {}
    run_step(STEP_YAHOO_DELIVERY, "yahoo_delivery", y_dv if y_dv.get("rows") else {},
             results, failed, lambda: _yahoo_delivery(y_dv, results, failed, on_step))

    orders = tasks.get("open_orders") or []
    run_step(STEP_OPEN_ORDERS, "open_orders", orders, results, failed,
             lambda: _open_orders(orders, results, failed, on_step))

    return results, failed


def _open_orders(changes, results, failed, on_step):
    """もらっている注文（出荷前）の発送方法を、変更後のサイズにそろえる。決まりは open_orders.py が正本。
    直さなかった注文は「スキップ」で伝票番号と理由を残す（黙って飛ばさない）。"""
    def add(target, state, message):
        results.append({"ステップ": STEP_OPEN_ORDERS, "対象": target, "状態": state, "メッセージ": message})

    if failed.get("ne_main"):
        # 商品マスタが古いままだと、次の受注自動処理で元の便に戻る。マスタと一緒にやり直す
        add(f"{len(changes)}商品", "失敗", "①が失敗したため、注文は直していません。①と一緒にやり直してください。")
        failed["open_orders"] = changes
        return
    if on_step:
        on_step("⑦ もらっている注文を確認中…")
    try:
        found = oo.find(ne_client.call, changes)
    except Exception as e:  # noqa: BLE001
        add(f"{len(changes)}商品", "失敗", str(e))
        failed["open_orders"] = changes
        return
    broken = False
    for rec in found:
        p = oo.public(rec)
        target = f"伝票{p['order_id']}"
        if rec["action"] == "manual":
            add(target, "スキップ", f"自動では直していません（{p['reason']}）。今：{p['from']}"
                + (f"／新しいサイズなら：{p['to']}" if p["to"] else ""))
        elif rec["action"] == "fix":
            try:
                oo.apply_one(ne_client.call, rec)
                add(target, "成功", f"{p['from']} → {p['to']}")
            except Exception as e:  # noqa: BLE001
                add(target, "失敗", str(e))
                broken = True
    if broken:
        failed["open_orders"] = changes      # 済んだ注文は、次は「同じ便」なので二重には直らない
    if not any(r["action"] != "same" for r in found):
        add(f"{len(changes)}商品", "成功", "直す注文はありませんでした。")


def _yahoo_prices(price_by_code, results, failed, on_step):
    """Yahoo価格を updateItems で更新し、reservePublish で店頭反映する。
    商品未登録（it-02002）だけは対象外として明示し、登録済み商品は除外後に再送する。"""
    if not price_by_code:
        return
    target = f"{len(price_by_code)}件"
    try:
        from lib.yahoo_api import client as yclient, items as yitems
        if on_step:
            on_step("⑤ Yahoo: トークン確認中…")
        yclient.access_token()            # 期限切れ間近なら自動リフレッシュ
        if on_step:
            on_step("⑤ Yahoo: 価格更新API(updateItems)を呼び出し中…")
        category_repairs = {}
        ok, errs, missing = yitems.update_prices_checked(
            price_by_code,
            on_category_repair=lambda code, detail: category_repairs.__setitem__(code, detail))
        missing_set = set(missing)
        update_map = {code: price for code, price in price_by_code.items()
                      if code not in missing_set}
        if missing:
            shown = "、".join(missing[:10]) + (" …" if len(missing) > 10 else "")
            results.append({"ステップ": STEP_YAHOO_PRICE,
                            "対象": f"{len(missing)}件（{shown}）", "状態": "スキップ",
                            "メッセージ": "Yahoo API it-02002（指定された商品は存在しません）のため"
                                         "価格更新の対象外にしました。Yahooの商品登録状況を確認してください。"})
        if errs:
            results.append({"ステップ": STEP_YAHOO_PRICE, "対象": f"{len(update_map)}件", "状態": "失敗",
                            "メッセージ": "／".join(errs[:5])})
            if update_map:
                failed["yahoo_price"] = update_map
            return
        if not update_map:
            return
        if on_step:
            on_step("⑤ Yahoo: 反映予約API(reservePublish)を呼び出し中…")
        perr = yitems.reserve_publish()   # 更新は自動反映されないので反映予約を1回
        if perr:
            results.append({"ステップ": STEP_YAHOO_PRICE, "対象": f"{len(update_map)}件", "状態": "失敗",
                            "メッセージ": "更新OKだが反映予約に失敗: " + "／".join(perr[:5])})
            failed["yahoo_price"] = update_map
        else:
            message = "更新＋反映予約 完了"
            if category_repairs:
                shown = "、".join(
                    f"{code}→{detail['category_id']}({detail.get('category_name') or '名称不明'})"
                    for code, detail in list(category_repairs.items())[:10])
                message += f"／プロダクトカテゴリ自動設定 {len(category_repairs)}件: {shown}"
            results.append({"ステップ": STEP_YAHOO_PRICE, "対象": f"{ok}件", "状態": "成功",
                            "メッセージ": message})
    except Exception as e:  # noqa: BLE001（認可切れ等もここで拾う。has_auth_errorが文言で判定）
        results.append({"ステップ": STEP_YAHOO_PRICE, "対象": target, "状態": "失敗",
                        "メッセージ": str(e)})
        failed["yahoo_price"] = price_by_code


def has_auth_error(results):
    """結果に認証切れ（要再認可）が含まれるか（NE/RMSどちらか）。"""
    return any("認証" in str(r.get("メッセージ", "")) or "認可" in str(r.get("メッセージ", ""))
               for r in results if r.get("状態") == "失敗")


def _yahoo_delivery(task, results, failed, on_step):
    """Yahoo配送グループを uploadItemFile（項目指定）で更新する。

    送る前に getItem で現在のグループを読み、**本当に変える必要があるものだけ**に絞る。
    便種が既に合っている商品（別キャリアのグループにいるだけ）は触らない。
    反映は非同期なので、成功＝「送信と反映予約まで完了」であり反映確認ではない
    （確認は batch/yahoo_queue_watch.py が日次で getItem を読んで行う）。
    """
    rows = (task or {}).get("rows") or []
    if not rows:
        return
    target = f"{len(rows)}件"
    try:
        from lib.yahoo_api import client as yclient, item_upload, items as yitems
        from lib.receiving import yahoo_delivery as ydv

        if on_step:
            on_step("⑥ Yahoo: 現在の配送グループを確認中…")
        yclient.access_token()            # 期限切れ間近なら自動リフレッシュ
        current = yitems.get_item_status([r["code"] for r in rows])
        plan = ydv.classify(rows, current, task.get("group_no"), task.get("group_bins"))

        if plan.already:
            # 触らないと決めた商品を控えに残すと、永久に一致せず赤のままになる。
            # 旧仕様で積まれた行もここで自動的に片付く。
            _resolve_delivery(task.get("folder"), [r["code"] for r in plan.already])
            shown = "、".join(f"{r['code']}(No.{r['現在No']})" for r in plan.already[:10])
            results.append({
                "ステップ": STEP_YAHOO_DELIVERY, "対象": f"{len(plan.already)}件（{shown}）",
                "状態": "スキップ",
                "メッセージ": "Yahoo側はすでにこの便種の配送グループです。"
                             "キャリアを勝手に変えないため対象外にしました。"})
        if plan.not_found:
            # Yahooは「登録されていれば更新してよい、未登録なら無視」の運用（2026-12-11 ユーザー）。
            # 価格改定（⑤の it-02002）と同じ扱い。商品区分（受注発注など）では判断しない。
            # 「失敗」にも控えにもしない。控えに積むと、待っても解消しないまま毎朝の点検が
            # 赤になり続ける（2026-12-11 artc7675 で14日間）。
            _resolve_delivery(task.get("folder"), [r["code"] for r in plan.not_found],
                              reason=yq_reason_unregistered())
            shown = "、".join(r["code"] for r in plan.not_found[:10])
            results.append({
                "ステップ": STEP_YAHOO_DELIVERY, "対象": f"{len(plan.not_found)}件（{shown}）",
                "状態": "スキップ",
                "メッセージ": "Yahooにこの商品が登録されていないため、"
                             "配送グループ更新の対象外にしました。"})
        for r in plan.unknown:
            results.append({
                "ステップ": STEP_YAHOO_DELIVERY, "対象": r["code"], "状態": "失敗",
                "メッセージ": r["理由"] + "（推測で書き換えず、対象外にしました）"})

        # 送る前にキューへ積む（＝反映確認待ちの控え）。ここで落ちても控えは残る。
        # 反映が確認できた行は日次点検(batch/yahoo_queue_watch.py)が外していく。
        # 「対象外（すでに同じ便種）」は積まない。積むと永久に一致せず赤のままになる。
        _enqueue_delivery(task.get("folder"), plan)

        if not plan.to_update:
            return

        # プロダクトカテゴリ未設定の商品は、配送グループだけ送っても
        # U-001-0363 で行ごと弾かれる。価格改定と同じ推定を使って一緒に埋める。
        # プロダクトカテゴリが未設定だと U-001-0363 で行ごと弾かれる。
        # 店内の類似商品からIDをコピーする方式は、コピー元が古いと無効なIDを
        # そのまま送ってしまうので使わない（2026-09-10 artc4168 で発生）。
        # Yahoo全体を語を減らしながら検索し、**末端まで降りた実在するID**を使う。
        categories, cat_failures, cat_detail = {}, {}, {}
        _need = ydv.needs_category(plan.to_update, force=bool(task.get("force_category")))
        # 値が入っていても、そのIDがYahooのマスタに無ければ弾かれ続ける。
        # 「値の有無」ではなく**Yahoo自身の判定**を根拠に、引き直す対象を足す。
        try:
            from lib.yahoo_api import upload_check as _uc
            _rejected = _uc.codes_rejected_for_category([r["code"] for r in plan.to_update])
        except Exception:  # noqa: BLE001
            _rejected = set()
        _need = list(dict.fromkeys(list(_need) + [r["code"] for r in plan.to_update
                                                  if r["code"] in _rejected]))
        if _need:
            from lib.yahoo_api import shop_category as ycategory
            for code in _need:
                name = (current.get(code) or {}).get("name") or ""
                if on_step:
                    on_step(f"⑥ Yahoo: {code} のプロダクトカテゴリを検索中…")
                picked = None
                try:
                    picked = ycategory.resolve_from_name(
                        name, on_step=(lambda m: on_step(f"⑥ Yahoo: {m}")) if on_step else None)
                    if not picked:
                        # 厳密さより「まず通すこと」を優先する（2026-09-10 方針）。
                        picked = ycategory.any_valid_category()
                except Exception as e:  # noqa: BLE001
                    cat_failures[code] = f"カテゴリ検索に失敗しました: {e}"
                    continue
                if picked:
                    cat_detail[code] = picked
                    categories[code] = picked["category_id"]
                else:
                    cat_failures[code] = ("Yahooのカテゴリ検索で有効なプロダクトカテゴリを"
                                          f"見つけられませんでした（商品名: {name or '不明'}）")
        for code, reason in cat_failures.items():
            results.append({
                "ステップ": STEP_YAHOO_DELIVERY, "対象": code, "状態": "失敗",
                "メッセージ": "プロダクトカテゴリが未設定で、補完もできませんでした。"
                             "この商品はカテゴリを設定しないと配送グループを更新できません: "
                             + str(reason)})

        if cat_detail:
            # 何を入れたかは必ず残す（厳密なカテゴリではないので、後で人が直せるように）。
            shown_cat = "、".join(
                f"{code}→{d['category_id']}（{d.get('path') or d.get('category_name') or '名称不明'}"
                f"／検索語: {d.get('query') or '-'}）"
                for code, d in list(cat_detail.items())[:10])
            results.append({
                "ステップ": STEP_YAHOO_DELIVERY, "対象": f"{len(cat_detail)}件",
                "状態": "成功",
                "メッセージ": "プロダクトカテゴリを自動設定してCSVに含めました（**厳密な分類では"
                             "ありません**。処理を通すためのものなので、必要なら後で直してください）: "
                             + shown_cat})

        batches = ydv.upload_batches(plan.to_update, categories)
        if not batches:
            failed["yahoo_delivery"] = dict(task, rows=plan.to_update)
            return
        sent = [c for b in batches for c in b["codes"]]
        shown = "、".join(f"{r['code']}→No.{r['no']}" for r in plan.to_update
                         if r["code"] in set(sent))
        if on_step:
            on_step("⑥ Yahoo: 商品アップロードAPI(項目指定)を呼び出し中…")
        for batch in batches:
            ok, errs = item_upload.upload_field_specified(
                batch["csv"], filename="yahoo_delivery.csv")
            if not ok:
                results.append({
                    "ステップ": STEP_YAHOO_DELIVERY,
                    "対象": f"{len(batch['codes'])}件（{'、'.join(batch['codes'][:10])}）",
                    "状態": "失敗", "メッセージ": "／".join(errs[:5])})
                failed["yahoo_delivery"] = dict(task, rows=plan.to_update)
                return
        # アップロード直後はYahooがファイルを処理中で、反映予約は ed-00006 で必ず断られる。
        # これは失敗ではなく順番待ちなので、少し待って試し直す。
        if on_step:
            on_step("⑥ Yahoo: 反映予約API(reservePublish)を呼び出し中…")
        published, busy, perr = yitems.reserve_publish_retry(
            on_wait=lambda n, total, w: on_step(
                f"⑥ Yahoo: アップロード処理中のため待機（{n}/{total}・{w}秒）…")
            if on_step else None)
        if busy:
            results.append({
                "ステップ": STEP_YAHOO_DELIVERY, "対象": f"{len(sent)}件（{shown}）",
                "状態": "スキップ",
                "メッセージ": "アップロードは完了しています。Yahoo側が処理中で反映予約"
                             "(reservePublish)がまだ受け付けられないため、**保留**にしました"
                             "（毎朝の点検が反映を確認し、まだなら予約し直します）。"})
            return
        if not published:
            results.append({
                "ステップ": STEP_YAHOO_DELIVERY, "対象": f"{len(sent)}件（{shown}）",
                "状態": "失敗",
                "メッセージ": "**アップロードは成功しています**が、反映予約(reservePublish)に"
                             "失敗しました。店頭反映が保留のままです: " + "／".join(perr[:5])})
            failed["yahoo_delivery"] = dict(task, rows=plan.to_update)
            return
        # 送りっぱなしにしない。ここで読み直して、反映されたかを結果に書く。
        # 「送った」で終わらせると、本当に反映されたかを人が別途確かめる往復が要る。
        _verify_delivery(yitems, plan.to_update, sent, task, results, on_step)
    except Exception as e:  # noqa: BLE001（認可切れ等もここで拾う）
        results.append({"ステップ": STEP_YAHOO_DELIVERY, "対象": target, "状態": "失敗",
                        "メッセージ": str(e)})
        failed["yahoo_delivery"] = task


def _enqueue_delivery(folder, plan):
    """反映確認待ちの控えをDriveのキューへ積む（失敗しても本処理は止めない）。"""
    if not folder:
        return
    try:
        from lib.pricing import export as ex
        from lib.receiving import yahoo_queue as yq

        rows = [{"code": r["code"],
                 yq.DELIVERY_VALUE_COLUMN: ex.YAHOO_DELIVERY_VALUE.get(r["便種"], r["便種"])}
                for r in (plan.to_update + plan.unknown)]   # 未登録は対象外なので積まない
        if rows:
            yq.append_delivery(rows, folder)
    except Exception:  # noqa: BLE001
        pass


def yq_reason_unregistered():
    from lib.receiving import yahoo_queue as yq
    return yq.REASON_UNREGISTERED


def _resolve_delivery(folder, codes, reason=None):
    """触る必要が無いと分かったコードを、反映確認待ちの控えから外す。"""
    if not folder or not codes:
        return
    try:
        from lib.receiving import yahoo_queue as yq
        yq.resolve_delivery(codes, folder, **({"reason": reason} if reason else {}))
    except Exception:  # noqa: BLE001
        pass


def _verify_delivery(yitems, to_update, sent, task, results, on_step, attempts=3, wait_seconds=6):
    """送った内容がYahooに入ったかを読み直して確かめ、結果に書く。

    反映は非同期なので数秒待って読み直す。それでも入っていなければ、
    現在の配送グループNoとプロダクトカテゴリをそのまま出す（推測しない）。
    弾かれる原因はほぼカテゴリなので、値が見えれば次の一手が決まる。
    """
    import time

    want = {r["code"]: r["no"] for r in to_update if r["code"] in set(sent)}
    if not want:
        return
    current = {}
    for attempt in range(1, attempts + 1):
        if on_step:
            on_step(f"⑥ Yahoo: 反映を確認中…（{attempt}/{attempts}）")
        current = yitems.get_item_status(list(want))
        done = [c for c, no in want.items()
                if (current.get(c) or {}).get("state") == yitems.STATE_OK
                and str((current.get(c) or {}).get("postage_set") or "").strip() == no]
        if len(done) == len(want):
            _resolve_delivery(task.get("folder"), done)
            results.append({
                "ステップ": STEP_YAHOO_DELIVERY, "対象": f"{len(done)}件（{'、'.join(done)}）",
                "状態": "成功", "メッセージ": "送信・反映まで確認しました（getItemで読み直して一致）。"})
            return
        if attempt < attempts:
            time.sleep(wait_seconds)

    done, pending = [], []
    for code, no in want.items():
        info = current.get(code) or {}
        cur = str(info.get("postage_set") or "").strip()
        if info.get("state") == yitems.STATE_OK and cur == no:
            done.append(code)
        else:
            cat = info.get("product_category")
            pending.append(f"{code}: 現在No.{cur or '未設定'}（あるべきNo.{no}）"
                           f"／プロダクトカテゴリ={cat if cat not in (None, '') else '未設定'}")
    if done:
        _resolve_delivery(task.get("folder"), done)
        results.append({
            "ステップ": STEP_YAHOO_DELIVERY, "対象": f"{len(done)}件（{'、'.join(done)}）",
            "状態": "成功", "メッセージ": "送信・反映まで確認しました。"})
    if pending:
        # 反映されない理由は Yahoo 自身がデータチェック履歴に書いている。
        # 推測せず、それをそのまま出す（ここを読まないと原因探しが人の往復になる）。
        from lib.yahoo_api import upload_check

        reasons, check_id = upload_check.describe_latest_errors(codes=list(want))
        detail = ("／".join(reasons[:10]) if reasons else
                  "Yahooのデータチェック履歴にエラーはありません"
                  "（反映処理がまだ終わっていない可能性）")
        results.append({
            "ステップ": STEP_YAHOO_DELIVERY, "対象": f"{len(pending)}件",
            "状態": "失敗",
            "メッセージ": ("アップロードは受け付けられましたが、"
                          f"{wait_seconds * attempts}秒待っても反映されていません。"
                          f"／**Yahooの判定**（check_id={check_id or '不明'}）: {detail}"
                          "／現在値: " + "／".join(pending[:10]))})

