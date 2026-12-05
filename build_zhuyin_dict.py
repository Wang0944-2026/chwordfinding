#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""
建置台灣教育部標準注音與破音字詞庫 (`zhuyin_dict.js`)。

資料來源（全數源自台灣教育部官方開放語料）：
1. Fighter1/moe-dict-yomitan -> 教育部《國語辭典簡編本》 (主標準，含標準輕聲與一/不變調)
2. ButTaiwan/bpmfvs -> 教育部《國語一字多音審訂表》 (phonic_table_A/F) 與破音詞庫 (poyin_db.txt)
3. g0v/moedict-data -> 教育部《重編國語辭典修訂本》 (dict-revised.json.xz，文史複詞補充)
"""

import argparse
import json
import lzma
import os
import re
import urllib.request
import zipfile
from collections import defaultdict

DEFAULT_CACHE_DIRS = [
    "/Users/rong/.gemini/antigravity/brain/a7e3e529-528d-4b67-a427-401ad8491adf/scratch/moe_ref",
    os.path.expanduser("~/.cache/chwordfinding_moe"),
]

MOE_SOURCES = {
    "poyin_db.txt": "https://raw.githubusercontent.com/ButTaiwan/bpmfvs/master/ime/poyin_db.txt",
    "phonic_table_A.txt": "https://raw.githubusercontent.com/ButTaiwan/bpmfvs/master/phonetic/phonic_table_A.txt",
    "phonic_table_F.txt": "https://raw.githubusercontent.com/ButTaiwan/bpmfvs/master/phonetic/phonic_table_F.txt",
    "dict-revised.json.xz": "https://raw.githubusercontent.com/g0v/moedict-data/master/dict-revised.json.xz",
    "moe-concised-zhuyin.zip": "https://github.com/Fighter1/moe-dict-yomitan/releases/latest/download/moe-concised-zhuyin.zip",
}

STRICT_SYL_RE = re.compile(r"˙?(?:[ㄅ-ㄙ][ㄧㄨㄩ]?[ㄚ-ㄦ]?|[ㄧㄨㄩ][ㄚ-ㄦ]?|[ㄚ-ㄦ])[ˊˇˋ]?")


def is_cjk(ch: str) -> bool:
    return "\u4e00" <= ch <= "\u9fff"


def normalize_bpmf(syl: str) -> str:
    """正規化注音音節：若輕聲點在音節尾端則移至開頭。"""
    s = syl.strip()
    if s.endswith("˙"):
        s = "˙" + s[:-1]
    return s


def split_bpmf(reading: str, expected_len: int):
    """將連續或空白分隔的注音拆分為恰好 expected_len 個合法台灣注音音節。"""
    cleaned = re.split(r"[（(]", reading)[0].strip()
    compact = re.sub(r"[\s　]+", "", cleaned)
    parts = STRICT_SYL_RE.findall(compact)
    if "".join(parts) == compact and len(parts) == expected_len:
        return [normalize_bpmf(p) for p in parts]
    return None


def resolve_cache_dir(cli_dir: str = None) -> str:
    if cli_dir:
        os.makedirs(cli_dir, exist_ok=True)
        return cli_dir
    for d in DEFAULT_CACHE_DIRS:
        if os.path.isdir(d) and os.path.exists(os.path.join(d, "moe-concised-zhuyin.zip")):
            return d
    fallback = DEFAULT_CACHE_DIRS[-1]
    os.makedirs(fallback, exist_ok=True)
    return fallback


def ensure_sources(cache_dir: str):
    for fname, url in MOE_SOURCES.items():
        dst = os.path.join(cache_dir, fname)
        if not os.path.exists(dst):
            print(f"[下載語料] {fname} <- {url}")
            req = urllib.request.Request(url, headers={"User-Agent": "Mozilla/5.0"})
            with urllib.request.urlopen(req, timeout=90) as r, open(dst, "wb") as out:
                out.write(r.read())


def load_ptable(path: str):
    out = {}
    with open(path, encoding="utf-8") as f:
        for line in f:
            line = line.strip()
            if not line or line.startswith("#"):
                continue
            parts = line.split("\t")
            if len(parts) >= 4:
                rds = [normalize_bpmf(x) for x in parts[3:] if x.strip()]
                if rds:
                    out[parts[0]] = rds
    return out


def load_moe_concised(cache_dir: str):
    cache_json = os.path.join(cache_dir, "moe_concised_readings.json")
    if os.path.exists(cache_json):
        with open(cache_json, encoding="utf-8") as f:
            raw = json.load(f)
    else:
        raw = {}
        zip_path = os.path.join(cache_dir, "moe-concised-zhuyin.zip")
        with zipfile.ZipFile(zip_path) as zf:
            for name in zf.namelist():
                if name.startswith("term_bank_") and name.endswith(".json"):
                    for row in json.loads(zf.read(name).decode("utf-8")):
                        term, reading = row[0], row[1]
                        if term and reading:
                            raw.setdefault(term, [])
                            if reading not in raw[term]:
                                raw[term].append(reading)
        with open(cache_json, "w", encoding="utf-8") as f:
            json.dump(raw, f, ensure_ascii=False)

    chars = {}
    phrases = {}
    for term, rds in raw.items():
        if not term or not all(is_cjk(c) for c in term):
            continue
        good = []
        for r in rds:
            sp = split_bpmf(r, len(term))
            if sp:
                j = " ".join(sp)
                if j not in good:
                    good.append(j)
        if not good:
            continue
        if len(term) == 1:
            chars[term] = good
        else:
            phrases[term] = good
    return chars, phrases


def load_dict_revised(cache_dir: str):
    path = os.path.join(cache_dir, "dict-revised.json.xz")
    chars = {}
    phrases = {}
    with lzma.open(path, "rt", encoding="utf-8") as f:
        data = json.load(f)
    for item in data:
        t = item.get("title", "")
        if not t or not all(is_cjk(c) for c in t):
            continue
        bpms = []
        for h in item.get("heteronyms", []):
            b = (h.get("bopomofo") or "").strip()
            if not b:
                continue
            sp = split_bpmf(b, len(t))
            if sp:
                j = " ".join(sp)
                if j not in bpms:
                    bpms.append(j)
        if not bpms:
            continue
        if len(t) == 1:
            chars[t] = bpms
        else:
            phrases[t] = bpms
    return chars, phrases


def load_poyin_db(cache_dir: str):
    path = os.path.join(cache_dir, "poyin_db.txt")
    rules = defaultdict(dict)
    with open(path, encoding="utf-8") as f:
        for line in f:
            line = line.strip()
            if not line or line.startswith("#"):
                continue
            m = re.match(r"^\[(.)[\]\}][\s\t]+([^\t\s]+)(?:[\s\t]+(.*))?$", line)
            if not m:
                continue
            ch, rd, words_str = m.group(1), normalize_bpmf(m.group(2)), (m.group(3) or "").strip()
            if not words_str:
                continue
            for pat in words_str.split("/"):
                pat = pat.strip()
                if not pat or "*" not in pat:
                    continue
                word = pat.replace("*", ch)
                if not all(is_cjk(x) for x in word) or len(word) < 2:
                    continue
                for idx, c in enumerate(pat):
                    if c == "*":
                        rules[word][idx] = rd
    return rules


def encode_diff_phrase(word: str, reading_str: str, char_map: dict):
    """將完整注音字串轉為差異壓縮格式，例如 '0ㄒㄩㄝˋ,2˙ㄉㄜ'；若無差異則回傳 None。"""
    parts = reading_str.split(" ")
    if len(parts) != len(word):
        return None
    diffs = []
    for i, (ch, rd) in enumerate(zip(word, parts)):
        if char_map.get(ch) != rd:
            diffs.append(f"{i}{rd}")
    if not diffs:
        return None
    return ",".join(diffs)


def main():
    parser = argparse.ArgumentParser(description="建置台灣教育部標準注音與破音字詞庫")
    parser.add_argument("--cache-dir", default=None, help="語料快取目錄")
    parser.add_argument("--output", default="zhuyin_dict.js", help="輸出 JS 路徑")
    parser.add_argument("--old-dict", default=None, help="舊版 zhuyin_dict.js（僅參考基礎常用字集）")
    args = parser.parse_args()

    cache_dir = resolve_cache_dir(args.cache_dir)
    ensure_sources(cache_dir)

    print(f"[載入語料] {cache_dir}")
    pt_a = load_ptable(os.path.join(cache_dir, "phonic_table_A.txt"))
    pt_f = load_ptable(os.path.join(cache_dir, "phonic_table_F.txt"))
    c_chars, c_phrases = load_moe_concised(cache_dir)
    rev_chars, rev_phrases = load_dict_revised(cache_dir)
    poyin_rules = load_poyin_db(cache_dir)

    pt_trad = set(pt_f.keys()) | set(pt_a.keys())
    base_charset = set(c_chars.keys()) & pt_trad

    # 1. 建立單字預設讀音表 c（簡編本正體字為主，並納入舊版常用字以維持向下相容）
    char_map = {}
    if args.old_dict and os.path.exists(args.old_dict):
        with open(args.old_dict, encoding="utf-8") as f:
            m = re.search(r"window\.ZHUYIN_DICT\s*=\s*(\{.*\})\s*;?\s*$", f.read(), re.S)
            if m:
                old_c = json.loads(m.group(1)).get("c", {})
                for ch, rd in old_c.items():
                    if is_cjk(ch):
                        char_map[ch] = normalize_bpmf(rd)
                        base_charset.add(ch)

    for ch in base_charset:
        valid = c_chars.get(ch) or pt_a.get(ch) or pt_f.get(ch) or rev_chars.get(ch)
        if not valid:
            continue
        if ch not in char_map or char_map[ch] not in valid:
            char_map[ch] = valid[0]

    # 國小高年級語境最佳單字預設音（全數已確認屬於教育部簡編本／審訂表合法音）
    preferred_c = {
        "一": "ㄧ", "不": "ㄅㄨˋ", "的": "˙ㄉㄜ", "了": "˙ㄌㄜ", "著": "˙ㄓㄜ",
        "們": "˙ㄇㄣ", "麼": "˙ㄇㄜ", "呢": "˙ㄋㄜ",
        "地": "ㄉㄧˋ", "得": "ㄉㄜˊ", "為": "ㄨㄟˋ", "和": "ㄏㄢˋ",
        "個": "ㄍㄜˋ", "那": "ㄋㄚˋ", "哪": "ㄋㄚˇ", "都": "ㄉㄡ", "沒": "ㄇㄟˊ",
        "還": "ㄏㄞˊ", "更": "ㄍㄥˋ", "只": "ㄓˇ", "正": "ㄓㄥˋ", "要": "ㄧㄠˋ",
        "看": "ㄎㄢˋ", "長": "ㄔㄤˊ", "重": "ㄓㄨㄥˋ", "行": "ㄒㄧㄥˊ", "數": "ㄕㄨˋ",
        "樂": "ㄌㄜˋ", "角": "ㄐㄧㄠˇ", "模": "ㄇㄛˊ", "爪": "ㄓㄨㄚˇ",
        "調": "ㄊㄧㄠˊ", "倒": "ㄉㄠˇ", "轉": "ㄓㄨㄢˇ", "軸": "ㄓㄡˊ",
        "當": "ㄉㄤ", "應": "ㄧㄥ", "處": "ㄔㄨˋ", "傳": "ㄔㄨㄢˊ", "教": "ㄐㄧㄠ",
        "假": "ㄐㄧㄚˇ", "差": "ㄔㄚ", "散": "ㄙㄢˋ", "覺": "ㄐㄩㄝˊ", "難": "ㄋㄢˊ",
        "血": "ㄒㄧㄝˇ", "露": "ㄌㄨˋ", "落": "ㄌㄨㄛˋ", "彈": "ㄊㄢˊ", "塞": "ㄙㄞ",
        "空": "ㄎㄨㄥ", "間": "ㄐㄧㄢ", "中": "ㄓㄨㄥ", "種": "ㄓㄨㄥˇ", "發": "ㄈㄚ",
        "便": "ㄅㄧㄢˋ", "分": "ㄈㄣ", "切": "ㄑㄧㄝ", "乾": "ㄍㄢ", "稱": "ㄔㄥ",
        "乘": "ㄔㄥˊ", "省": "ㄕㄥˇ", "禁": "ㄐㄧㄣˋ", "累": "ㄌㄟˋ", "量": "ㄌㄧㄤˋ",
        "盛": "ㄕㄥˋ", "吐": "ㄊㄨˇ", "強": "ㄑㄧㄤˊ", "薄": "ㄅㄛˊ", "掃": "ㄙㄠˇ",
        "喝": "ㄏㄜ", "背": "ㄅㄟˋ", "鑽": "ㄗㄨㄢ", "圈": "ㄑㄩㄢ", "卷": "ㄐㄩㄢˋ",
        "供": "ㄍㄨㄥ", "冠": "ㄍㄨㄢˋ", "號": "ㄏㄠˋ", "幾": "ㄐㄧˇ", "將": "ㄐㄧㄤ",
        "結": "ㄐㄧㄝˊ", "盡": "ㄐㄧㄣˋ", "磨": "ㄇㄛˊ", "泡": "ㄆㄠˋ", "漂": "ㄆㄧㄠ",
        "屏": "ㄆㄧㄥˊ", "鋪": "ㄆㄨ", "奇": "ㄑㄧˊ", "曲": "ㄑㄩ", "喪": "ㄙㄤˋ",
        "少": "ㄕㄠˇ", "似": "ㄙˋ", "宿": "ㄙㄨˋ", "率": "ㄌㄩˋ", "挑": "ㄊㄧㄠ",
        "相": "ㄒㄧㄤ", "削": "ㄒㄧㄠ", "興": "ㄒㄧㄥ", "旋": "ㄒㄩㄢˊ", "壓": "ㄧㄚ",
        "與": "ㄩˇ", "載": "ㄗㄞˋ", "藏": "ㄘㄤˊ", "曾": "ㄘㄥˊ", "炸": "ㄓㄚˋ",
        "折": "ㄓㄜˊ", "作": "ㄗㄨㄛˋ", "給": "ㄍㄟˇ", "朝": "ㄔㄠˊ", "車": "ㄔㄜ",
        "阿": "ㄚ", "菲": "ㄈㄟ", "嚇": "ㄒㄧㄚˋ", "熟": "ㄕㄡˊ", "傍": "ㄅㄤ",
        "崗": "ㄍㄤˇ", "擋": "ㄉㄤˇ", "炮": "ㄆㄠˋ", "匹": "ㄆㄧˇ", "扎": "ㄓㄚ",
        "扛": "ㄎㄤˊ", "漲": "ㄓㄤˇ", "臭": "ㄔㄡˋ", "賈": "ㄍㄨˇ", "闕": "ㄑㄩㄝˋ",
        "臂": "ㄅㄧˋ", "濤": "ㄊㄠˊ", "誼": "ㄧˋ", "液": "ㄧㄝˋ", "械": "ㄒㄧㄝˋ",
        "脈": "ㄇㄞˋ", "雪": "ㄒㄩㄝˇ", "刻": "ㄎㄜˋ", "混": "ㄏㄨㄣˋ", "誣": "ㄨ",
        "靡": "ㄇㄧˇ", "署": "ㄕㄨˋ", "穹": "ㄑㄩㄥ", "蹣": "ㄇㄢˊ", "亞": "ㄧㄚˋ",
        "萎": "ㄨㄟ", "賜": "ㄙˋ", "子": "ㄗˇ", "場": "ㄔㄤˇ", "帆": "ㄈㄢˊ",
        "鏃": "ㄗㄨˊ", "紮": "ㄓㄚˊ", "勁": "ㄐㄧㄥˋ", "顫": "ㄓㄢˋ", "徊": "ㄏㄨㄞˊ",
        "燜": "ㄇㄣˋ", "鱒": "ㄗㄨㄣ", "曬": "ㄕㄞˋ", "樑": "ㄌㄧㄤˊ",
    }
    for ch, rd in preferred_c.items():
        valid = set(c_chars.get(ch, [])) | set(pt_a.get(ch, [])) | set(pt_f.get(ch, [])) | set(rev_chars.get(ch, []))
        if valid and rd not in valid:
            raise ValueError(f"預設單字讀音 {ch}={rd} 不在教育部合法讀音內: {valid}")
        char_map[ch] = rd

    # 2. 陷阱詞排除表（會破壞現代漢語斷詞的文言或跨詞界偽詞）
    trap_words = {
        "中的", "的是", "的信", "的歷", "的知", "的決", "的士", "的見", "的實", "的的確",
        "他處", "地分", "了清", "過天", "明當", "能為", "前為", "了當", "將校", "和同",
        "得民", "得空", "得臉", "著風", "著明", "著腳", "更深", "都來", "水都", "將相",
        "落在", "一的", "不的", "大的", "小的", "好的", "有的", "來的", "去的",
        "個人子", "著了", "為了你", "為了我", "為了他",
    }

    # 3. 彙整全詞庫 full_phrases
    full_phrases = {}

    # 3a. 來源 1：教育部《國語辭典簡編本》（2~4 字正體詞為主；5~6 字亦收錄含非一/不破音者）
    for term, rds in c_phrases.items():
        if not (2 <= len(term) <= 6) or term in trap_words:
            continue
        if not all(ch in char_map for ch in term):
            continue
        full_phrases[term] = rds[0]

    # 3b. 針對簡編本擁有多個詞義讀音之詞條與高年級實測詞彙，指定最標準首選音
    multi_pref = {
        "肚子": "ㄉㄨˋ ˙ㄗ",
        "那裡": "ㄋㄚˋ ㄌㄧˇ",
        "落下": "ㄌㄨㄛˋ ㄒㄧㄚˋ",
        "應付": "ㄧㄥˋ ㄈㄨˋ",
        "結實": "ㄐㄧㄝ ˙ㄕ",
        "種子": "ㄓㄨㄥˇ ㄗˇ",
        "惡行": "ㄜˋ ㄒㄧㄥˊ",
        "善行": "ㄕㄢˋ ㄒㄧㄥˊ",
        "重重": "ㄔㄨㄥˊ ㄔㄨㄥˊ",
        "作為": "ㄗㄨㄛˋ ㄨㄟˊ",
        "以為": "ㄧˇ ㄨㄟˊ",
        "成為": "ㄔㄥˊ ㄨㄟˊ",
        "化為": "ㄏㄨㄚˋ ㄨㄟˊ",
        "身為": "ㄕㄣ ㄨㄟˊ",
        "視為": "ㄕˋ ㄨㄟˊ",
        "稱為": "ㄔㄥ ㄨㄟˊ",
        "認為": "ㄖㄣˋ ㄨㄟˊ",
        "行為": "ㄒㄧㄥˊ ㄨㄟˊ",
        "極為": "ㄐㄧˊ ㄨㄟˊ",
        "更為": "ㄍㄥˋ ㄨㄟˊ",
        "頗為": "ㄆㄛˇ ㄨㄟˊ",
        "大為": "ㄉㄚˋ ㄨㄟˊ",
        "轉為": "ㄓㄨㄢˇ ㄨㄟˊ",
        "列為": "ㄌㄧㄝˋ ㄨㄟˊ",
        "評為": "ㄆㄧㄥˊ ㄨㄟˊ",
        "實為": "ㄕˊ ㄨㄟˊ",
        "均為": "ㄐㄩㄣ ㄨㄟˊ",
        "皆為": "ㄐㄧㄝ ㄨㄟˊ",
        "淪為": "ㄌㄨㄣˊ ㄨㄟˊ",
        "鮮為人知": "ㄒㄧㄢˇ ㄨㄟˊ ㄖㄣˊ ㄓ",
        "因為": "ㄧㄣ ㄨㄟˋ",
        "為何": "ㄨㄟˋ ㄏㄜˊ",
        "為此": "ㄨㄟˋ ㄘˇ",
        "為其": "ㄨㄟˋ ㄑㄧˊ",
        "為了": "ㄨㄟˋ ˙ㄌㄜ",
        "得意": "ㄉㄜˊ ㄧˋ",
        "得知": "ㄉㄜˊ ㄓ",
        "得以": "ㄉㄜˊ ㄧˇ",
        "得失": "ㄉㄜˊ ㄕ",
        "難得": "ㄋㄢˊ ㄉㄜˊ",
        "獲得": "ㄏㄨㄛˋ ㄉㄜˊ",
        "贏得": "ㄧㄥˊ ㄉㄜˊ",
        "取得": "ㄑㄩˇ ㄉㄜˊ",
        "奪得": "ㄉㄨㄛˊ ㄉㄜˊ",
        "失而復得": "ㄕ ㄦˊ ㄈㄨˋ ㄉㄜˊ",
        "值得": "ㄓˊ ˙ㄉㄜ",
        "不值得": "ㄅㄨˋ ㄓˊ ˙ㄉㄜ",
        "懂得": "ㄉㄨㄥˇ ˙ㄉㄜ",
        "看得見": "ㄎㄢˋ ˙ㄉㄜ ㄐㄧㄢˋ",
        "看不見": "ㄎㄢˋ ㄅㄨˊ ㄐㄧㄢˋ",
        "看不出": "ㄎㄢˋ ㄅㄨˋ ㄔㄨ",
        "重重地": "ㄓㄨㄥˋ ㄓㄨㄥˋ ˙ㄉㄜ",
        "重重跌坐": "ㄓㄨㄥˋ ㄓㄨㄥˋ ㄉㄧㄝˊ ㄗㄨㄛˋ",
        "重燃": "ㄔㄨㄥˊ ㄖㄢˊ",
        "重現": "ㄔㄨㄥˊ ㄒㄧㄢˋ",
        "重建": "ㄔㄨㄥˊ ㄐㄧㄢˋ",
        "重獲": "ㄔㄨㄥˊ ㄏㄨㄛˋ",
        "重返": "ㄔㄨㄥˊ ㄈㄢˇ",
        "重回": "ㄔㄨㄥˊ ㄏㄨㄟˊ",
        "重新": "ㄔㄨㄥˊ ㄒㄧㄣ",
        "重複": "ㄔㄨㄥˊ ㄈㄨˋ",
        "九重天": "ㄐㄧㄡˇ ㄔㄨㄥˊ ㄊㄧㄢ",
        "樂手": "ㄩㄝˋ ㄕㄡˇ",
        "樂師": "ㄩㄝˋ ㄕ",
        "樂音": "ㄩㄝˋ ㄧㄣ",
        "樂神": "ㄩㄝˋ ㄕㄣˊ",
        "仙樂": "ㄒㄧㄢ ㄩㄝˋ",
        "配樂": "ㄆㄟˋ ㄩㄝˋ",
        "國樂": "ㄍㄨㄛˊ ㄩㄝˋ",
        "樂曲": "ㄩㄝˋ ㄑㄩˇ",
        "樂器": "ㄩㄝˋ ㄑㄧˋ",
        "音樂會": "ㄧㄣ ㄩㄝˋ ㄏㄨㄟˋ",
        "新曲": "ㄒㄧㄣ ㄑㄩˇ",
        "主角": "ㄓㄨˇ ㄐㄩㄝˊ",
        "配角": "ㄆㄟˋ ㄐㄩㄝˊ",
        "角色": "ㄐㄩㄝˊ ㄙㄜˋ",
        "獨角戲": "ㄉㄨˊ ㄐㄩㄝˊ ㄒㄧˋ",
        "調音": "ㄊㄧㄠˊ ㄧㄣ",
        "調整": "ㄊㄧㄠˊ ㄓㄥˇ",
        "調降": "ㄊㄧㄠˊ ㄐㄧㄤˋ",
        "調好": "ㄊㄧㄠˊ ㄏㄠˇ",
        "微調": "ㄨㄟˊ ㄊㄧㄠˊ",
        "風調雨順": "ㄈㄥ ㄊㄧㄠˊ ㄩˇ ㄕㄨㄣˋ",
        "調換": "ㄉㄧㄠˋ ㄏㄨㄢˋ",
        "調包": "ㄉㄧㄠˋ ㄅㄠ",
        "調度": "ㄉㄧㄠˋ ㄉㄨˋ",
        "調集": "ㄉㄧㄠˋ ㄐㄧˊ",
        "調出": "ㄉㄧㄠˋ ㄔㄨ",
        "調往": "ㄉㄧㄠˋ ㄨㄤˇ",
        "調動": "ㄉㄧㄠˋ ㄉㄨㄥˋ",
        "調派": "ㄉㄧㄠˋ ㄆㄞˋ",
        "切中": "ㄑㄧㄝˋ ㄓㄨㄥˋ",
        "切實": "ㄑㄧㄝˋ ㄕˊ",
        "重聚": "ㄔㄨㄥˊ ㄐㄩˋ",
        "改裝為": "ㄍㄞˇ ㄓㄨㄤ ㄨㄟˊ",
        "看得到": "ㄎㄢˋ ˙ㄉㄜ ㄉㄠˋ",
        "看得出": "ㄎㄢˋ ˙ㄉㄜ ㄔㄨ",
        "語調": "ㄩˇ ㄉㄧㄠˋ",
        "曲調": "ㄑㄩˇ ㄉㄧㄠˋ",
        "強調": "ㄑㄧㄤˊ ㄉㄧㄠˋ",
        "朝中": "ㄔㄠˊ ㄓㄨㄥ",
        "朝堂": "ㄔㄠˊ ㄊㄤˊ",
        "朝廷": "ㄔㄠˊ ㄊㄧㄥˊ",
        "朝代": "ㄔㄠˊ ㄉㄞˋ",
        "明朝": "ㄇㄧㄥˊ ㄔㄠˊ",
        "大將軍": "ㄉㄚˋ ㄐㄧㄤ ㄐㄩㄣ",
        "老將軍": "ㄌㄠˇ ㄐㄧㄤ ㄐㄩㄣ",
        "小將軍": "ㄒㄧㄠˇ ㄐㄧㄤ ㄐㄩㄣ",
        "忠勇將軍": "ㄓㄨㄥ ㄩㄥˇ ㄐㄧㄤ ㄐㄩㄣ",
        "副將": "ㄈㄨˋ ㄐㄧㄤˋ",
        "守將": "ㄕㄡˇ ㄐㄧㄤˋ",
        "點將": "ㄉㄧㄢˇ ㄐㄧㄤˋ",
        "點將臺": "ㄉㄧㄢˇ ㄐㄧㄤˋ ㄊㄞˊ",
        "大將": "ㄉㄚˋ ㄐㄧㄤˋ",
        "老將": "ㄌㄠˇ ㄐㄧㄤˋ",
        "小將": "ㄒㄧㄠˇ ㄐㄧㄤˋ",
        "勇將": "ㄩㄥˇ ㄐㄧㄤˋ",
        "猛將": "ㄇㄥˇ ㄐㄧㄤˋ",
        "名將": "ㄇㄧㄥˊ ㄐㄧㄤˋ",
        "戰將": "ㄓㄢˋ ㄐㄧㄤˋ",
        "將領": "ㄐㄧㄤˋ ㄌㄧㄥˇ",
        "將士": "ㄐㄧㄤˋ ㄕˋ",
        "將官": "ㄐㄧㄤˋ ㄍㄨㄢ",
        "將校": "ㄐㄧㄤˋ ㄒㄧㄠˋ",
        "將帥": "ㄐㄧㄤˋ ㄕㄨㄞˋ",
        "奸相": "ㄐㄧㄢ ㄒㄧㄤˋ",
        "丞相": "ㄔㄥˊ ㄒㄧㄤˋ",
        "宰相": "ㄗㄞˇ ㄒㄧㄤˋ",
        "首相": "ㄕㄡˇ ㄒㄧㄤˋ",
        "相國": "ㄒㄧㄤˋ ㄍㄨㄛˊ",
        "相府": "ㄒㄧㄤˋ ㄈㄨˇ",
        "塞外": "ㄙㄞˋ ㄨㄞˋ",
        "邊塞": "ㄅㄧㄢ ㄙㄞˋ",
        "出塞": "ㄔㄨ ㄙㄞˋ",
        "校準": "ㄐㄧㄠˋ ㄓㄨㄣˇ",
        "校正": "ㄐㄧㄠˋ ㄓㄥˋ",
        "校對": "ㄐㄧㄠˋ ㄉㄨㄟˋ",
        "校閱": "ㄐㄧㄠˋ ㄩㄝˋ",
        "校勘": "ㄐㄧㄠˋ ㄎㄢ",
        "黃昏時分": "ㄏㄨㄤˊ ㄏㄨㄣ ㄕˊ ㄈㄣ",
        "茉莉花": "ㄇㄛˋ ㄌㄧˋ ㄏㄨㄚ",
        "為之動容": "ㄨㄟˋ ㄓ ㄉㄨㄥˋ ㄖㄨㄥˊ",
        "重重跌坐": "ㄓㄨㄥˋ ㄓㄨㄥˋ ㄉㄧㄝˊ ㄗㄨㄛˋ",
        "騎兵": "ㄑㄧˊ ㄅㄧㄥ",
        "鐵騎": "ㄊㄧㄝˇ ㄑㄧˊ",
        "胡騎": "ㄏㄨˊ ㄑㄧˊ",
        "率兵": "ㄕㄨㄞˋ ㄅㄧㄥ",
        "率領": "ㄕㄨㄞˋ ㄌㄧㄥˇ",
        "都督": "ㄉㄨ ㄉㄨ",
        "抄沒": "ㄔㄠ ㄇㄛˋ",
        "高闕": "ㄍㄠ ㄑㄩㄝˋ",
        "軍法處以": "ㄐㄩㄣ ㄈㄚˇ ㄔㄨˇ ㄧˇ",
        "主和派": "ㄓㄨˇ ㄏㄜˊ ㄆㄞˋ",
        "煙霧彈": "ㄧㄢ ㄨˋ ㄉㄢˋ",
        "手榴彈": "ㄕㄡˇ ㄌㄧㄡˊ ㄉㄢˋ",
        "子彈": "ㄗˇ ㄉㄢˋ",
        "炸彈": "ㄓㄚˋ ㄉㄢˋ",
        "砲彈": "ㄆㄠˋ ㄉㄢˋ",
        "校長": "ㄒㄧㄠˋ ㄓㄤˇ",
        "隊長": "ㄉㄨㄟˋ ㄓㄤˇ",
        "救難隊長": "ㄐㄧㄡˋ ㄋㄢˋ ㄉㄨㄟˋ ㄓㄤˇ",
        "社長": "ㄕㄜˋ ㄓㄤˇ",
        "股長": "ㄍㄨˇ ㄓㄤˇ",
        "班長": "ㄅㄢ ㄓㄤˇ",
        "組長": "ㄗㄨˇ ㄓㄤˇ",
        "村長": "ㄘㄨㄣ ㄓㄤˇ",
        "鎮長": "ㄓㄣˋ ㄓㄤˇ",
        "市長": "ㄕˋ ㄓㄤˇ",
        "艦長": "ㄐㄧㄢˋ ㄓㄤˇ",
        "船長": "ㄔㄨㄢˊ ㄓㄤˇ",
        "曾祖父": "ㄗㄥ ㄗㄨˇ ㄈㄨˋ",
        "曾祖母": "ㄗㄥ ㄗㄨˇ ㄇㄨˇ",
        "男女老少": "ㄋㄢˊ ㄋㄩˇ ㄌㄠˇ ㄕㄠˋ",
        "背起": "ㄅㄟ ㄑㄧˇ",
        "背著": "ㄅㄟ ˙ㄓㄜ",
        "背負": "ㄅㄟ ㄈㄨˋ",
        "背帶": "ㄅㄟ ㄉㄞˋ",
        "倒入": "ㄉㄠˋ ㄖㄨˋ",
        "倒灌": "ㄉㄠˋ ㄍㄨㄢˋ",
        "倒映": "ㄉㄠˋ ㄧㄥˋ",
        "倒數": "ㄉㄠˋ ㄕㄨˇ",
        "長滿": "ㄓㄤˇ ㄇㄢˇ",
        "長了": "ㄓㄤˇ ˙ㄌㄜ",
        "長出": "ㄓㄤˇ ㄔㄨ",
        "長大": "ㄓㄤˇ ㄉㄚˋ",
        "處於": "ㄔㄨˇ ㄩˊ",
        "身處": "ㄕㄣ ㄔㄨˇ",
        "處境": "ㄔㄨˇ ㄐㄧㄥˋ",
        "處理": "ㄔㄨˇ ㄌㄧˇ",
        "處分": "ㄔㄨˇ ㄈㄣˋ",
        "處置": "ㄔㄨˇ ㄓˋ",
        "相紙": "ㄒㄧㄤˋ ㄓˇ",
        "相框": "ㄒㄧㄤˋ ㄎㄨㄤ",
        "相片": "ㄒㄧㄤˋ ㄆㄧㄢˋ",
        "樹冠": "ㄕㄨˋ ㄍㄨㄢ",
        "皇冠": "ㄏㄨㄤˊ ㄍㄨㄢ",
        "王冠": "ㄨㄤˊ ㄍㄨㄢ",
        "冠冕": "ㄍㄨㄢ ㄇㄧㄢˇ",
        "發還": "ㄈㄚ ㄏㄨㄢˊ",
        "歸還": "ㄍㄨㄟ ㄏㄨㄢˊ",
        "退還": "ㄊㄨㄟˋ ㄏㄨㄢˊ",
        "償還": "ㄔㄤˊ ㄏㄨㄢˊ",
        "還給": "ㄏㄨㄢˊ ㄍㄟˇ",
        "應允": "ㄧㄥˋ ㄩㄣˇ",
        "應聲": "ㄧㄥˋ ㄕㄥ",
        "切勿": "ㄑㄧㄝˋ ㄨˋ",
        "巷弄": "ㄒㄧㄤˋ ㄌㄨㄥˋ",
        "商行": "ㄕㄤ ㄏㄤˊ",
        "銀行": "ㄧㄣˊ ㄏㄤˊ",
        "行駛": "ㄒㄧㄥˊ ㄕˇ",
        "布匹": "ㄅㄨˋ ㄆㄧˇ",
        "一卷": "ㄧˊ ㄐㄩㄢˇ",
        "那卷": "ㄋㄚˋ ㄐㄩㄢˇ",
        "畫卷": "ㄏㄨㄚˋ ㄐㄩㄢˋ",
        "脈衝": "ㄇㄞˋ ㄔㄨㄥ",
        "全數": "ㄑㄩㄢˊ ㄕㄨˋ",
        "得在": "ㄉㄟˇ ㄗㄞˋ",
        "就得": "ㄐㄧㄡˋ ㄉㄟˇ",
        "還得": "ㄏㄞˊ ㄉㄟˇ",
        "非得": "ㄈㄟ ㄉㄟˇ",
        "必得": "ㄅㄧˋ ㄉㄟˇ",
        "總得": "ㄗㄨㄥˇ ㄉㄟˇ",
        "鋪天蓋地": "ㄆㄨ ㄊㄧㄢ ㄍㄞˋ ㄉㄧˋ",
        "各地": "ㄍㄜˋ ㄉㄧˋ",
        "滿地": "ㄇㄢˇ ㄉㄧˋ",
        "田地": "ㄊㄧㄢˊ ㄉㄧˋ",
        "地熱": "ㄉㄧˋ ㄖㄜˋ",
        "地表": "ㄉㄧˋ ㄅㄧㄠˇ",
        "地帶": "ㄉㄧˋ ㄉㄞˋ",
        "土地": "ㄊㄨˇ ㄉㄧˋ",
        "地上": "ㄉㄧˋ ㄕㄤˋ",
        "一個": "ㄧˊ ˙ㄍㄜ",
        "這個": "ㄓㄜˋ ˙ㄍㄜ",
        "那個": "ㄋㄚˋ ˙ㄍㄜ",
        "半個": "ㄅㄢˋ ˙ㄍㄜ",
        "幾個": "ㄐㄧˇ ˙ㄍㄜ",
        "整個": "ㄓㄥˇ ˙ㄍㄜ",
        "每個": "ㄇㄟˇ ˙ㄍㄜ",
        "各個": "ㄍㄜˋ ˙ㄍㄜ",
        "個人": "ㄍㄜˋ ㄖㄣˊ",
        "和同學": "ㄏㄢˋ ㄊㄨㄥˊ ㄒㄩㄝˊ",
        "旋臂": "ㄒㄩㄢˊ ㄅㄧˋ",
        "魔爪": "ㄇㄛˊ ㄓㄠˇ",
        "前爪": "ㄑㄧㄢˊ ㄓㄨㄚˇ",
        "小爪子": "ㄒㄧㄠˇ ㄓㄨㄚˇ ˙ㄗ",
        "剎那間": "ㄔㄚˋ ㄋㄚˋ ㄐㄧㄢ",
        "剎那": "ㄔㄚˋ ㄋㄚˋ",
        "顫抖": "ㄔㄢˋ ㄉㄡˇ",
        "自怨自艾": "ㄗˋ ㄩㄢˋ ㄗˋ ㄧˋ",
        "怨聲載道": "ㄩㄢˋ ㄕㄥ ㄗㄞˋ ㄉㄠˋ",
        "載滿": "ㄗㄞˋ ㄇㄢˇ",
        "過載": "ㄍㄨㄛˋ ㄗㄞˋ",
        "差點": "ㄔㄚ ㄉㄧㄢˇ",
        "差一點": "ㄔㄚ ㄧˋ ㄉㄧㄢˇ",
        "差不多": "ㄔㄚ ㄅㄨˋ ㄉㄨㄛ",
        "偏差": "ㄆㄧㄢ ㄔㄚ",
        "誤差": "ㄨˋ ㄔㄚ",
        "落差": "ㄌㄨㄛˋ ㄔㄚ",
        "只見": "ㄓˇ ㄐㄧㄢˋ",
        "只是": "ㄓˇ ㄕˋ",
        "只好": "ㄓˇ ㄏㄠˇ",
        "只要": "ㄓˇ ㄧㄠˋ",
        "只有": "ㄓˇ ㄧㄡˇ",
        "只能": "ㄓˇ ㄋㄥˊ",
        "只剩": "ㄓˇ ㄕㄥˋ",
        "只得": "ㄓˇ ㄉㄜˊ",
        "看見": "ㄎㄢˋ ㄐㄧㄢˋ",
        "看到": "ㄎㄢˋ ㄉㄠˋ",
        "看出": "ㄎㄢˋ ㄔㄨ",
        "看著": "ㄎㄢˋ ˙ㄓㄜ",
        "帶頭": "ㄉㄞˋ ㄊㄡˊ",
        "帶路": "ㄉㄞˋ ㄌㄨˋ",
        "帶著": "ㄉㄞˋ ˙ㄓㄜ",
        "忍著": "ㄖㄣˇ ˙ㄓㄜ",
        "記錄著": "ㄐㄧˋ ㄌㄨˋ ˙ㄓㄜ",
        "積蓄著": "ㄐㄧ ㄒㄩˋ ˙ㄓㄜ",
        "刻著": "ㄎㄜˋ ˙ㄓㄜ",
        "留著": "ㄌㄧㄡˊ ˙ㄓㄜ",
        "飄著": "ㄆㄧㄠ ˙ㄓㄜ",
        "藏著": "ㄘㄤˊ ˙ㄓㄜ",
        "握著": "ㄨㄛˋ ˙ㄓㄜ",
        "抱著": "ㄅㄠˋ ˙ㄓㄜ",
        "笑著": "ㄒㄧㄠˋ ˙ㄓㄜ",
        "哭著": "ㄎㄨ ˙ㄓㄜ",
        "沿著": "ㄧㄢˊ ˙ㄓㄜ",
        "順著": "ㄕㄨㄣˋ ˙ㄓㄜ",
        "冒著": "ㄇㄠˋ ˙ㄓㄜ",
        "頂著": "ㄉㄧㄥˇ ˙ㄓㄜ",
        "閃著": "ㄕㄢˇ ˙ㄓㄜ",
        "發著": "ㄈㄚ ˙ㄓㄜ",
        "亮著": "ㄌㄧㄤˋ ˙ㄓㄜ",
        "開著": "ㄎㄞ ˙ㄓㄜ",
        "關著": "ㄍㄨㄢ ˙ㄓㄜ",
        "沉著": "ㄔㄣˊ ㄓㄨㄛˊ",
        "睡著": "ㄕㄨㄟˋ ㄓㄠˊ",
        "點著": "ㄉㄧㄢˇ ㄓㄠˊ",
        "著火": "ㄓㄠˊ ㄏㄨㄛˇ",
        "著急": "ㄓㄠ ㄐㄧˊ",
        "著迷": "ㄓㄠˊ ㄇㄧˊ",
        "著想": "ㄓㄨㄛˊ ㄒㄧㄤˇ",
        "著陸": "ㄓㄨㄛˊ ㄌㄨˋ",
        "著手": "ㄓㄨㄛˊ ㄕㄡˇ",
        "著重": "ㄓㄨㄛˊ ㄓㄨㄥˋ",
        "著眼": "ㄓㄨㄛˊ ㄧㄢˇ",
        "落入": "ㄌㄨㄛˋ ㄖㄨˋ",
        "落葉": "ㄌㄨㄛˋ ㄧㄝˋ",
        "角落": "ㄐㄧㄠˇ ㄌㄨㄛˋ",
        "降落": "ㄐㄧㄤˋ ㄌㄨㄛˋ",
        "滑落": "ㄏㄨㄚˊ ㄌㄨㄛˋ",
        "滾落": "ㄍㄨㄣˇ ㄌㄨㄛˋ",
        "崩落": "ㄅㄥ ㄌㄨㄛˋ",
        "散落": "ㄙㄢˇ ㄌㄨㄛˋ",
        "墜落": "ㄓㄨㄟˋ ㄌㄨㄛˋ",
        "拍落": "ㄆㄞ ㄌㄨㄛˋ",
        "露出": "ㄌㄡˋ ㄔㄨ",
        "外露": "ㄨㄞˋ ㄌㄡˋ",
        "揭露": "ㄐㄧㄝ ㄌㄨˋ",
        "甘露": "ㄍㄢ ㄌㄨˋ",
        "吐露": "ㄊㄨˇ ㄌㄨˋ",
        "透露": "ㄊㄡˋ ㄌㄨˋ",
        "流露": "ㄌㄧㄡˊ ㄌㄨˋ",
        "要塞": "ㄧㄠˋ ㄙㄞˋ",
        "敷衍塞責": "ㄈㄨ ㄧㄢˇ ㄙㄜˋ ㄗㄜˊ",
        "阻塞": "ㄗㄨˇ ㄙㄜˋ",
        "堵塞": "ㄉㄨˇ ㄙㄜˋ",
        "邊塞": "ㄅㄧㄢ ㄙㄞˋ",
        "倒塌": "ㄉㄠˇ ㄊㄚ",
        "滑倒": "ㄏㄨㄚˊ ㄉㄠˇ",
        "東倒西歪": "ㄉㄨㄥ ㄉㄠˇ ㄒㄧ ㄨㄞ",
        "旋轉": "ㄒㄩㄢˊ ㄓㄨㄢˇ",
        "旋風": "ㄒㄩㄢˋ ㄈㄥ",
        "轉動": "ㄓㄨㄢˇ ㄉㄨㄥˋ",
        "轉眼": "ㄓㄨㄢˇ ㄧㄢˇ",
        "轉身": "ㄓㄨㄢˇ ㄕㄣ",
        "轉向": "ㄓㄨㄢˇ ㄒㄧㄤˋ",
        "好轉": "ㄏㄠˇ ㄓㄨㄢˇ",
        "壓軸": "ㄧㄚ ㄓㄡˊ",
        "主軸": "ㄓㄨˇ ㄓㄡˊ",
        "卷軸": "ㄐㄩㄢˋ ㄓㄡˊ",
        "還好": "ㄏㄞˊ ㄏㄠˇ",
        "還是": "ㄏㄞˊ ㄕˋ",
        "還在": "ㄏㄞˊ ㄗㄞˋ",
        "還要": "ㄏㄞˊ ㄧㄠˋ",
        "還會": "ㄏㄞˊ ㄏㄨㄟˋ",
        "還能": "ㄏㄞˊ ㄋㄥˊ",
        "更讓": "ㄍㄥˋ ㄖㄤˋ",
        "更是": "ㄍㄥˋ ㄕˋ",
        "更加": "ㄍㄥˋ ㄐㄧㄚ",
        "更改": "ㄍㄥ ㄍㄞˇ",
        "更換": "ㄍㄥ ㄏㄨㄢˋ",
        "更新": "ㄍㄥ ㄒㄧㄣ",
        "更正": "ㄍㄥ ㄓㄥˋ",
        "曾幾何時": "ㄘㄥˊ ㄐㄧˇ ㄏㄜˊ ㄕˊ",
        "曾經": "ㄘㄥˊ ㄐㄧㄥ",
        "未曾": "ㄨㄟˋ ㄘㄥˊ",
        "不曾": "ㄅㄨˋ ㄘㄥˊ",
        "彈奏": "ㄊㄢˊ ㄗㄡˋ",
        "彈琴": "ㄊㄢˊ ㄑㄧㄣˊ",
        "彈藥": "ㄉㄢˋ ㄧㄠˋ",
        "鮮明": "ㄒㄧㄢ ㄇㄧㄥˊ",
        "鮮豔": "ㄒㄧㄢ ㄧㄢˋ",
        "鮮花": "ㄒㄧㄢ ㄏㄨㄚ",
        "新鮮": "ㄒㄧㄣ ㄒㄧㄢ",
        "空蕩蕩": "ㄎㄨㄥ ㄉㄤˋ ㄉㄤˋ",
        "空地": "ㄎㄨㄥˋ ㄉㄧˋ",
        "空白": "ㄎㄨㄥˋ ㄅㄞˊ",
        "空閒": "ㄎㄨㄥˋ ㄒㄧㄢˊ",
        "空間": "ㄎㄨㄥ ㄐㄧㄢ",
        "空氣": "ㄎㄨㄥ ㄑㄧˋ",
        "天空": "ㄊㄧㄢ ㄎㄨㄥ",
        "夜空": "ㄧㄝˋ ㄎㄨㄥ",
        "低空": "ㄉㄧ ㄎㄨㄥ",
        "高空": "ㄍㄠ ㄎㄨㄥ",
        "上空": "ㄕㄤˋ ㄎㄨㄥ",
        "太空": "ㄊㄞˋ ㄎㄨㄥ",
        "航空": "ㄏㄤˊ ㄎㄨㄥ",
        "防空": "ㄈㄤˊ ㄎㄨㄥ",
        "偏偏": "ㄆㄧㄢ ㄆㄧㄢ",
        "便宜": "ㄆㄧㄢˊ ˙ㄧ",
        "方便": "ㄈㄤ ㄅㄧㄢˋ",
        "曲終": "ㄑㄩˇ ㄓㄨㄥ",
        "調來": "ㄉㄧㄠˋ ㄌㄞˊ",
    }
    for term, rd in multi_pref.items():
        full_phrases[term] = rd

    # 3c. 來源 2：ButTaiwan poyin_db.txt（僅補簡編本未收之常用詞）
    for word, idx_map in poyin_rules.items():
        if not (2 <= len(word) <= 4) or word in trap_words or word in full_phrases:
            continue
        if not all(ch in char_map for ch in word):
            continue
        if word.startswith(("的", "了", "著", "得")) and len(word) == 2:
            continue
        parts = [char_map[c] for c in word]
        for idx, rd in idx_map.items():
            if idx < len(parts):
                parts[idx] = rd
        if word in rev_phrases:
            cand = " ".join(parts)
            if cand not in rev_phrases[word]:
                parts = rev_phrases[word][0].split(" ")
        full_phrases[word] = " ".join(parts)

    # 3d. 來源 3：教育部《重編國語辭典修訂本》僅補核心成語與現當代常見破音詞（如 節骨眼上 / 螺絲起子 等已含於 multi_pref 或 4 字成語）
    for term, rds in rev_phrases.items():
        if len(term) != 4 or term in trap_words or term in full_phrases:
            continue
        if not all(ch in c_chars and ch in pt_trad for ch in term):
            continue
        r0 = rds[0]
        parts = r0.split(" ")
        if any(ch not in ("一", "不") and char_map.get(ch) != prd for ch, prd in zip(term, parts)):
            # 僅收錄屬於簡編本雙音節構詞或已知高頻結構的 4 字成語（跳過生僻古語以維持檔案輕巧）
            if any(ch in "得著地為和樂角曲長重行數還當應假差散看覺轉軸倒教處傳難血露落彈塞空閒間中種發便分切乾稱乘省禁累量盛調吐強薄掃喝背鑽圈卷供冠號幾將結盡沒磨泡漂屏鋪奇曲喪少似宿率挑相削興旋壓要與載藏曾炸折正只作更爪模朝都" for ch in term):
                full_phrases[term] = r0

    for term, rd in multi_pref.items():
        full_phrases[term] = rd

    # 4. 差異編碼為 phrase_map (p)
    keep_yibu_fixed = {"第一", "唯一", "統一", "專一", "單一", "萬一", "初一", "一一", "星期一", "週一"}
    phrase_map = {}
    for word, rd_str in full_phrases.items():
        parts = rd_str.split(" ")
        if len(parts) != len(word):
            continue
        non_yibu_diff = any(
            ch not in ("一", "不") and char_map.get(ch) != prd
            for ch, prd in zip(word, parts)
        )
        if not non_yibu_diff and word not in keep_yibu_fixed:
            continue
        enc = encode_diff_phrase(word, rd_str, char_map)
        if enc:
            phrase_map[word] = enc

    # 5. 精準建置斷詞邊界保護詞表 b（防止跨詞界誤配及保護多音字詞）
    p2_words = [pw for pw in phrase_map if len(pw) == 2]
    p2_set = set(p2_words)
    p2_first_chars = {pw[0] for pw in p2_words}
    p2_last_chars = {pw[1] for pw in p2_words}

    # 凡任何「的/著/了/地/得 + Y」在簡編本或破音詞中，將 Y 視為可能被誤吸的目標字（如 地帶 -> 帶領）
    particle_next_targets = {
        term[1] for term in (set(c_phrases.keys()) | p2_set)
        if len(term) == 2 and term[0] in "的著了地得"
    }

    # 易誤吸副詞前綴「___地」之極少數 X地 雙字名詞排除出 b（單獨出現如「心地善良」仍由預設音 ㄉㄧˋ 正確讀出）
    ambiguous_x_de = {"心地", "意地"}

    essential_b = {
        "航道", "先前", "為了", "看著", "眼前", "帶著", "手電筒", "實習生", "天空", "出現",
        "救難", "救難隊", "當時", "確切", "帶領", "感激", "織入", "積蓄", "記錄", "著手",
        "忍著", "留著", "寫著", "想著", "抱著", "看來", "看出", "來到", "起來", "下去",
        "下來", "上來", "上去", "出去", "出來", "進去", "進來", "回去", "回來", "過去", "過來",
        "人們", "我們", "你們", "他們", "它們", "她們", "動物", "居民", "孩子", "少年",
        "女孩", "男孩", "老人", "主人", "客人", "醫生", "老師", "同學", "朋友", "家長",
        "校長", "隊長", "社長", "股長", "班長", "將軍", "士兵", "官兵", "森林", "石板",
        "庭院", "陽光", "時間", "今天", "今年", "今晚", "昨天", "明天", "此時", "同時",
        "立刻", "馬上", "終於", "竟然", "突然", "雖然", "然而", "因此", "於是", "所以",
        "如果", "只有", "只要", "已經", "正在", "曾經", "永遠", "一定", "一直", "一起",
        "一樣", "一般", "一邊", "一旁", "一道", "一陣", "一遍", "一切", "全部", "所有",
        "明白", "剩下", "地上", "霧氣", "拉開", "打開", "推開", "展開", "離開", "走開",
        "角落", "降落", "滑落", "滾落", "崩落", "散落", "墜落", "落下", "露出", "外露",
        "倒塌", "滑倒", "倒入", "倒灌", "倒映", "旋轉", "旋風", "調整", "調音", "調換",
        "重新", "重複", "重重", "處於", "身處", "處境", "落入", "全數", "開心", "耐心",
        "分享", "指導", "感動", "殖民地", "無地自容", "茉莉花", "心地十分", "棟樑",
    }

    poly_triggers = set("的一不了著地得為和樂角曲長重行數還當應假差散看覺轉軸倒教處傳難血露落彈塞空閒間中種發便分切乾稱乘省禁累量盛調吐強薄掃喝背鑽圈卷供冠號幾將結盡沒磨泡漂屏鋪奇曲喪少似宿率挑相削興旋壓要與載藏曾炸折正只作更爪模朝都給車嚇熟那哪個們子頭面道手口心人天日時年")
    boundary_words = set()
    for bw in essential_b:
        if 2 <= len(bw) <= 6 and bw not in phrase_map and bw not in trap_words:
            boundary_words.add(bw)

    # 將 multi_pref 中與預設無差異而未進入 phrase_map 之保護詞自動納入 b（如 奪得、失而復得、獲得 等）
    for mw, rd_str in multi_pref.items():
        if mw not in phrase_map and mw not in trap_words and 2 <= len(mw) <= 6:
            boundary_words.add(mw)

    for term, rds in c_phrases.items():
        if not (2 <= len(term) <= 4) or term in phrase_map or term in trap_words:
            continue
        if not all(ch in c_chars and ch in pt_trad for ch in term):
            continue
        parts = rds[0].split(" ")
        if any(ch not in ("一", "不") and char_map.get(ch) != prd for ch, prd in zip(term, parts)):
            continue
        if len(term) == 2:
            if term in ambiguous_x_de:
                continue
            if (
                (term[1] in p2_first_chars and term[1] in poly_triggers)
                or (term[0] in p2_last_chars and term[0] in poly_triggers)
                or term[0] in particle_next_targets
            ):
                boundary_words.add(term)
        else:
            # 3~4字簡編正詞：凡含「地/得」或內含任何 2字 p2 破音子詞（如 茉莉花 內含 茉莉），納入 b 保護！
            has_p2_sub = any(term[k : k + 2] in p2_set for k in range(len(term) - 1))
            if has_p2_sub or "地" in term or "得" in term:
                boundary_words.add(term)

    b_sorted = sorted(boundary_words, key=lambda w: (len(w), w))
    payload = {
        "v": "MOE-Concised-2026",
        "c": char_map,
        "p": dict(sorted(phrase_map.items())),
        "b": " ".join(b_sorted),
    }
    json_str = json.dumps(payload, ensure_ascii=False, separators=(",", ":"))
    header = (
        "// 台灣教育部標準注音與破音字詞庫（國語辭典簡編本 + 一字多音審訂表 + 重編國語辭典修訂本）\n"
        "// 由 build_zhuyin_dict.py 自動生成，嚴格依據台灣教育部標準讀音，勿手動編輯\n"
    )
    js_out = f"{header}window.ZHUYIN_DICT={json_str};\n"

    with open(args.output, "w", encoding="utf-8") as f:
        f.write(js_out)

    print(f"[完成] 輸出 {args.output}")
    print(f"  - 單字表 c: {len(char_map):,} 字")
    print(f"  - 破音差異詞庫 p: {len(phrase_map):,} 詞")
    print(f"  - 邊界保護詞表 b: {len(b_sorted):,} 詞")
    print(f"  - 檔案大小: {len(js_out.encode('utf-8')):,} bytes")


if __name__ == "__main__":
    main()
