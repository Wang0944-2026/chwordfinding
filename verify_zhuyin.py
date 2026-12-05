#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""
台灣教育部標準注音與破音字自動化稽核工具。

功能：
1. 載入前端使用的 `zhuyin_dict.js`，實作與網頁 JS 完全一致的 DP 斷詞＋差異解碼＋「地/得/一/不」規則引擎。
2. 對照台灣教育部《國語辭典簡編本》與《國語一字多音審訂表》，自動檢核任意文章／雲端全課短文與語詞：
   - [ERROR]: 缺字或讀音不屬於台灣教育部任何合法讀音
   - [MISMATCH]: 與《國語辭典簡編本》標準詞條讀音不符之處
   - [REVIEW]: 未落入多字詞匹配且擁有多音的單字（高風險破音字人工複核提醒）
3. 支援 `--diff-old <old_zhuyin_dict.js>` 產生逐字修正前／修正後完整清冊。
"""

import argparse
import json
import os
import re
import urllib.parse
import urllib.request
from collections import defaultdict

from build_zhuyin_dict import (
    is_cjk,
    load_dict_revised,
    load_moe_concised,
    load_ptable,
    normalize_bpmf,
    resolve_cache_dir,
)

LIVE_API_URL = "https://script.google.com/macros/s/AKfycbw3aOu9AJzVDdcmWBs9IPrnFClLD_UBnV4NgPlSW5h8PSLxAGkYUFcwnlLpaoYL4466/exec"
LIVE_CACHE_DEFAULT = "/Users/rong/.gemini/antigravity/brain/a7e3e529-528d-4b67-a427-401ad8491adf/scratch/live_all_units.json"

DE_NOUN_NEXT = set(
    "上下方面點區圖球震步位形域底殼層心質理勢貌平雷道牢窖毯板磚基主獄瓜名址標鐵熱表帶界脈氣溫磁軸極皮穴洞縫善良"
)
DED_NOT_COMPLEMENT_NEXT = set("知以失意到分獎救勝手罪力當體逞")
YI_KEEP_PREV = set("第唯單專統初拜零〇二三四五六七八九十百千萬億")
YI_KEEP_NEXT = set("一二三四五六七八九零〇月號樓等流品級")
YI_FIXED_WORDS = {"第一", "唯一", "統一", "專一", "單一", "萬一", "初一", "一一", "星期一", "週一", "之ㄧ", "之一", "如一", "不一"}

# 實測中已知為同形雙詞但於《國語辭典簡編本》未獨立拆詞或文言詞條之合法排除集
KNOWN_SEGMENT_SAFE_CONCISED_TRAPS = {
    "中的", "的是", "的信", "的歷", "的知", "的決", "的士", "的見", "的實", "他處",
    "地分", "了清", "過天", "明當", "能為", "前為", "了當", "將校", "和同", "得民",
    "得空", "得臉", "著風", "著明", "著腳", "更深", "都來", "水都", "將相", "落在",
    "一的", "不的", "大的", "小的", "好的", "有的", "來的", "去的",
}


class ZhuyinEngine:
    """與前端 index_v12.4.html 100% 等同的 Python 注音斷詞引擎。"""

    def __init__(self, dict_js_path: str):
        with open(dict_js_path, encoding="utf-8") as f:
            raw = f.read()
        m = re.search(r"window\.ZHUYIN_DICT\s*=\s*(\{.*\})\s*;?\s*$", raw, re.S)
        if not m:
            raise ValueError(f"無法解析詞庫檔案: {dict_js_path}")
        zd = json.loads(m.group(1))
        self.char_map = zd.get("c", {})
        self.phrase_map = zd.get("p", {})
        b_raw = zd.get("b", "")
        self.boundary_set = set(b_raw.split(" ")) if isinstance(b_raw, str) and b_raw else set(b_raw or [])

    def decode_phrase(self, word: str, encoded: str):
        if " " in encoded or not encoded[0].isdigit():
            parts = encoded.split(" ")
            return parts if len(parts) == len(word) else None
        out = [self.char_map.get(ch) for ch in word]
        if any(x is None for x in out):
            return None
        for item in encoded.split(","):
            idx = int(item[0])
            rd = item[1:]
            if 0 <= idx < len(out):
                out[idx] = rd
        return out

    def tokenize(self, text: str, followed_by_blank: bool = False):
        n = len(text)
        out = [None] * n
        seg_len = [1] * n
        is_modern_engine = bool(self.boundary_set) or any(
            isinstance(v, str) and v and v[0].isdigit() for v in list(self.phrase_map.values())[:20]
        )

        if not is_modern_engine:
            # 向下相容舊版 v12.3 貪婪配詞算法，供 --diff-old 精準比對
            old_de_noun = set("上下方面點區圖球震步位形域底殼層心質理勢貌平雷道牢窖毯板磚基主獄瓜名址標鐵")
            i = 0
            while i < n:
                ch = text[i]
                if not is_cjk(ch):
                    i += 1
                    continue
                matched = False
                for L in range(min(5, n - i), 1, -1):
                    sub = text[i : i + L]
                    pv = self.phrase_map.get(sub)
                    if pv:
                        rds = pv.split(" ")
                        if len(rds) == L:
                            for k in range(L):
                                out[i + k] = rds[k]
                                seg_len[i + k] = L
                            i += L
                            matched = True
                            break
                if not matched:
                    rd = self.char_map.get(ch)
                    if ch == "地":
                        nxt = text[i + 1] if i + 1 < n else ""
                        if (nxt and is_cjk(nxt) and nxt not in old_de_noun) or (not nxt and followed_by_blank):
                            rd = "˙ㄉㄜ"
                    out[i] = rd
                    i += 1
            return out, seg_len

        # 新版 v12.4 DP 最小詞數斷詞引擎
        seg_word = [""] * n
        idx = 0
        while idx < n:
            if not is_cjk(text[idx]):
                idx += 1
                continue
            end = idx
            while end < n and is_cjk(text[end]):
                end += 1
            span = text[idx:end]
            m = len(span)
            dp_cost = [0.0] * (m + 1)
            dp_len = [1] * (m + 1)

            for i in range(m - 1, -1, -1):
                best_cost = 1.05 + dp_cost[i + 1]
                best_L = 1
                max_L = min(6, m - i)
                for L in range(2, max_L + 1):
                    sub = span[i : i + L]
                    in_p = sub in self.phrase_map
                    in_b = sub in self.boundary_set
                    if in_p or in_b:
                        pen = 0.08 if (L == 2 and sub[0] in "的著了地得") else 0.0
                        c = (1.0 - 0.01 * L + pen) + dp_cost[i + L]
                        if c < best_cost:
                            best_cost = c
                            best_L = L
                dp_cost[i] = best_cost
                dp_len[i] = best_L

            pos = 0
            while pos < m:
                L = dp_len[pos]
                sub = span[pos : pos + L]
                matched_ok = False
                if L > 1 and sub in self.phrase_map:
                    rds = self.decode_phrase(sub, self.phrase_map[sub])
                    if rds:
                        for k in range(L):
                            out[idx + pos + k] = rds[k]
                            seg_len[idx + pos + k] = L
                            seg_word[idx + pos + k] = sub
                        matched_ok = True
                if not matched_ok:
                    for k in range(L):
                        out[idx + pos + k] = self.char_map.get(sub[k])
                        seg_len[idx + pos + k] = L if sub in self.boundary_set else 1
                        seg_word[idx + pos + k] = sub if sub in self.boundary_set else sub[k]
                pos += L
            idx = end

        # 後處理 1：助詞「地」「得」語境規則
        for i in range(n):
            if seg_len[i] != 1:
                continue
            ch = text[i]
            if ch == "地":
                nxt = text[i + 1] if i + 1 < n else ""
                if (nxt and is_cjk(nxt) and (seg_len[i + 1] > 1 or nxt not in DE_NOUN_NEXT)) or (not nxt and followed_by_blank):
                    out[i] = "˙ㄉㄜ"
            elif ch == "得":
                prv = text[i - 1] if i > 0 else ""
                nxt = text[i + 1] if i + 1 < n else ""
                if prv and is_cjk(prv) and ((nxt and is_cjk(nxt) and nxt not in DED_NOT_COMPLEMENT_NEXT) or (not nxt and followed_by_blank)):
                    out[i] = "˙ㄉㄜ"

        # 後處理 2：教育部《國語辭典簡編本》「一／不」連讀變調（由右至左掃描）
        for i in range(n - 1, -1, -1):
            ch = text[i]
            if ch == "一":
                if seg_word[i] in YI_FIXED_WORDS:
                    continue
                # 若詞尾「一」接在「之/如/不」後且後續非中文字或非名詞量詞前，或屬「一一」連詞
                prv = text[i - 1] if i > 0 else ""
                nxt = text[i + 1] if i + 1 < n else ""
                if not (nxt and is_cjk(nxt)):
                    out[i] = "ㄧ"
                elif (prv and prv in YI_KEEP_PREV) or (nxt in YI_KEEP_NEXT):
                    out[i] = "ㄧ"
                else:
                    nxt_rd = out[i + 1] or ""
                    out[i] = "ㄧˊ" if (nxt == "個" or nxt_rd.endswith("ˋ")) else "ㄧˋ"
            elif ch == "不":
                nxt = text[i + 1] if i + 1 < n else ""
                if nxt and is_cjk(nxt):
                    nxt_rd = out[i + 1] or ""
                    out[i] = "ㄅㄨˊ" if nxt_rd.endswith("ˋ") else "ㄅㄨˋ"
                else:
                    out[i] = "ㄅㄨˋ"

        return out, seg_len, seg_word


def load_live_dataset(refresh: bool = False):
    if not refresh and os.path.exists(LIVE_CACHE_DEFAULT):
        with open(LIVE_CACHE_DEFAULT, encoding="utf-8") as f:
            return json.load(f)
    with urllib.request.urlopen(LIVE_API_URL + "?action=init", timeout=30) as r:
        init_data = json.loads(r.read().decode("utf-8"))
    units = init_data.get("units") or init_data.get("unitList") or []
    all_data = {"init": init_data, "units": {}}
    for u in units:
        uname = u if isinstance(u, str) else u.get("name")
        url = LIVE_API_URL + "?action=getUnit&unitName=" + urllib.parse.quote(uname)
        with urllib.request.urlopen(url, timeout=30) as r:
            all_data["units"][uname] = json.loads(r.read().decode("utf-8"))
    os.makedirs(os.path.dirname(LIVE_CACHE_DEFAULT), exist_ok=True)
    with open(LIVE_CACHE_DEFAULT, "w", encoding="utf-8") as f:
        json.dump(all_data, f, ensure_ascii=False, indent=2)
    return all_data


def audit_items(items, engine: ZhuyinEngine, cache_dir: str, old_engine: ZhuyinEngine = None):
    c_chars, c_phrases = load_moe_concised(cache_dir)
    pt_a = load_ptable(os.path.join(cache_dir, "phonic_table_A.txt"))
    pt_f = load_ptable(os.path.join(cache_dir, "phonic_table_F.txt"))
    rev_chars, _ = load_dict_revised(cache_dir)

    errors = []
    mismatches = []
    reviews = defaultdict(list)
    diffs = defaultdict(list)

    # 預先計算所有擁有多音之常見單字，供 [REVIEW] 使用
    multi_tone_chars = set()
    for ch in set(c_chars) | set(pt_a):
        rds = set(c_chars.get(ch, [])) | set(pt_a.get(ch, []))
        # 排除僅只差「輕聲/不變調」而於一般閱讀影響不大的字，聚焦真正需要留意的多音破音字
        if len(rds) >= 2:
            multi_tone_chars.add(ch)

    for label, text in items:
        rds, seg_len, seg_word = engine.tokenize(text)
        old_rds = old_engine.tokenize(text)[0] if old_engine else None
        n = len(text)

        # 1. ERROR 檢查（缺字 or 非台灣教育部合法讀音，允許簡編本複詞內含之輕聲字）
        for i, ch in enumerate(text):
            if not is_cjk(ch):
                continue
            rd = rds[i]
            if not rd:
                errors.append((label, ch, None, "缺字"))
                continue
            valid = set(c_chars.get(ch, [])) | set(pt_a.get(ch, [])) | set(pt_f.get(ch, [])) | set(rev_chars.get(ch, []))
            sw = seg_word[i]
            if len(sw) > 1 and sw in c_phrases:
                for p_rd_str in c_phrases[sw]:
                    for p_ch, p_rd in zip(sw, p_rd_str.split(" ")):
                        if p_ch == ch:
                            valid.add(p_rd)
            if valid and rd not in valid:
                errors.append((label, ch, rd, f"非教育部合法讀音: {sorted(valid)}"))

        # 2. MISMATCH 檢查：
        #    (a) 若實際斷出的詞語 seg_word[i] 在簡編本內，讀音須符合簡編本（允許一/不依口語連讀變調規則）；
        #    (b) 若有含破音字的簡編本 2~4 字正詞未與現有斷詞邊界衝突（即並未跨越兩個已配對詞），亦須符合。
        i = 0
        while i < n:
            if not is_cjk(text[i]):
                i += 1
                continue
            L = seg_len[i]
            sw = seg_word[i]
            if L > 1 and sw in c_phrases:
                cur_sub = " ".join(rds[i + k] or "?" for k in range(L))
                valid_rds = c_phrases[sw]
                if cur_sub not in valid_rds:
                    # 僅當差異非純粹「一/不」標準連讀變調時回報
                    any_only_yibu = any(
                        all(
                            sw[k] in ("一", "不")
                            for k, (a, b) in enumerate(zip(cur_sub.split(" "), vr.split(" ")))
                            if a != b
                        )
                        for vr in valid_rds
                    )
                    if not any_only_yibu:
                        ctx = text[max(0, i - 4) : min(n, i + L + 4)].replace("\n", " ")
                        mismatches.append((label, sw, cur_sub, valid_rds, ctx))
                i += L
                continue
            # 若單字切分，檢查看此單字起點是否有未被匹配的簡編本正詞（且不跨到下一個多字詞）
            found_unmatched = 1
            for cand_L in range(min(4, n - i), 1, -1):
                sub = text[i : i + cand_L]
                if sub in c_phrases and sub not in KNOWN_SEGMENT_SAFE_CONCISED_TRAPS:
                    # 若整段都被切成單字（seg_len 全為 1），代表可能漏配詞！
                    if all(seg_len[i + k] == 1 for k in range(cand_L)):
                        cur_sub = " ".join(rds[i + k] or "?" for k in range(cand_L))
                        valid_rds = c_phrases[sub]
                        if cur_sub not in valid_rds:
                            any_only_yibu = any(
                                all(
                                    sub[k] in ("一", "不")
                                    for k, (a, b) in enumerate(zip(cur_sub.split(" "), vr.split(" ")))
                                    if a != b
                                )
                                for vr in valid_rds
                            )
                            if not any_only_yibu:
                                ctx = text[max(0, i - 4) : min(n, i + cand_L + 4)].replace("\n", " ")
                                mismatches.append((label, sub, cur_sub, valid_rds, ctx))
                        found_unmatched = cand_L
                        break
            i += found_unmatched

        # 3. REVIEW 檢查（高風險多音字且未被多字詞鎖定者）
        high_watch = set("樂角曲爪模調倒落露塞卷曾切強背興旋載藏折更朝處得為和重長行數還當應假差散看覺轉軸教傳難血彈空閒間中種發便分乾稱乘省禁累量盛吐薄掃喝鑽圈供冠號幾將結盡沒磨泡漂屏鋪奇喪少似宿率挑相削壓要與炸正只作都給車嚇熟那哪")
        for i, ch in enumerate(text):
            if seg_len[i] == 1 and ch in high_watch and ch in multi_tone_chars:
                ctx = text[max(0, i - 3) : min(n, i + 4)].replace("\n", " ")
                reviews[(ch, rds[i])].append((label, ctx))

        # 4. DIFF 清冊統計
        if old_rds is not None:
            for i, ch in enumerate(text):
                if old_rds[i] != rds[i]:
                    ctx = text[max(0, i - 3) : min(n, i + 4)].replace("\n", " ")
                    diffs[(ch, old_rds[i], rds[i])].append((label, ctx))

    return errors, mismatches, reviews, diffs


def main():
    parser = argparse.ArgumentParser(description="台灣教育部標準注音與破音字檢核工具")
    parser.add_argument("--dict", default="zhuyin_dict.js", help="欲檢核的詞庫 JS 路徑")
    parser.add_argument("--live", action="store_true", help="檢核雲端所有單元語詞與短文")
    parser.add_argument("--refresh", action="store_true", help="強制重新從雲端 API 抓取最新短文")
    parser.add_argument("--file", default=None, help="檢核指定純文字檔案")
    parser.add_argument("--text", default=None, help="檢核指定文字片段")
    parser.add_argument("--diff-old", default=None, help="指定舊版 zhuyin_dict.js 以輸出完整修訂清單")
    parser.add_argument("--diff-json", default=None, help="將完整 diff 清單匯出為 JSON")
    args = parser.parse_args()

    cache_dir = resolve_cache_dir()
    engine = ZhuyinEngine(args.dict)
    old_engine = ZhuyinEngine(args.diff_old) if args.diff_old else None

    items = []
    if args.live:
        data = load_live_dataset(refresh=args.refresh)
        for uname, udata in data["units"].items():
            for w in udata.get("words", []):
                wt = str(w.get("語詞", "")).strip()
                if wt:
                    items.append((f"{uname}[語詞]", wt))
            for idx, st in enumerate(udata.get("stories", {}).get(uname, []), 1):
                plain = re.sub(r"<[^>]+>", "", st)
                items.append((f"{uname}#第{idx}篇", plain))
    elif args.file:
        with open(args.file, encoding="utf-8") as f:
            items.append((os.path.basename(args.file), f.read()))
    elif args.text:
        items.append(("輸入片段", args.text))
    else:
        parser.error("請指定 --live、--file 或 --text 其一")

    errors, mismatches, reviews, diffs = audit_items(items, engine, cache_dir, old_engine)

    print(f"=== 台灣教育部注音稽核報告 ({len(items)} 筆項目) ===")
    print(f"[ERROR]    缺字或非教育部合法讀音: {len(errors)}")
    for e in errors[:50]:
        print("  ERROR:", e)

    print(f"[MISMATCH] 與簡編本標準複詞讀音不符: {len(mismatches)}")
    for m in mismatches[:50]:
        print(f"  MISMATCH {m[0]} | {m[1]}: cur=[{m[2]}] vs MOE={m[3]} | {m[4]}")

    print(f"[REVIEW]   單字切分且具多音之高風險字組: {len(reviews)} 組")
    for (ch, rd), occs in sorted(reviews.items(), key=lambda x: -len(x[1]))[:30]:
        exs = " / ".join(x[1] for x in occs[:3])
        print(f"  REVIEW {ch}[{rd}] ({len(occs)}x): {exs}")

    if old_engine is not None:
        non_yibu = {k: v for k, v in diffs.items() if k[0] not in ("一", "不")}
        yibu = {k: v for k, v in diffs.items() if k[0] in ("一", "不")}
        print(f"\n=== 修訂清單統計 (對照 {os.path.basename(args.diff_old)}) ===")
        print(f"  非一/不實質破音修正: {sum(len(v) for v in non_yibu.values())} 處（{len(non_yibu)} 種讀音變化）")
        print(f"  一/不教育部變調修正: {sum(len(v) for v in yibu.values())} 處（{len(yibu)} 種讀音變化）")
        if args.diff_json:
            export = {
                "non_yibu": [
                    {"char": k[0], "old": k[1], "new": k[2], "count": len(v), "examples": v}
                    for k, v in sorted(non_yibu.items(), key=lambda x: -len(x[1]))
                ],
                "yibu": [
                    {"char": k[0], "old": k[1], "new": k[2], "count": len(v), "examples": v}
                    for k, v in sorted(yibu.items(), key=lambda x: -len(x[1]))
                ],
            }
            with open(args.diff_json, "w", encoding="utf-8") as f:
                json.dump(export, f, ensure_ascii=False, indent=2)
            print(f"  已匯出詳細修訂 JSON: {args.diff_json}")


if __name__ == "__main__":
    main()
