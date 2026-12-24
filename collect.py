#!/usr/bin/env python3
"""국토교통부 아파트 매매 실거래가를 받아 5년 신저가를 계산하고 site/data 에 저장합니다.

GitHub Actions가 매일 실행합니다. 인증키는 환경변수 DATA_GO_KR_KEY 로만 받습니다.
raw/ 에는 받은 거래가 지역·연도별로 쌓이며, 다음 실행 때는 최근 월만 다시 받습니다.
"""
import csv, json, os, re, shutil, sys, threading, urllib.error, urllib.parse, urllib.request
import xml.etree.ElementTree as ET
from concurrent.futures import ThreadPoolExecutor, as_completed
from datetime import date, datetime, timedelta, timezone

API_URL = "https://apis.data.go.kr/1613000/RTMSDataSvcAptTradeDev/getRTMSDataSvcAptTradeDev"
WINDOW_YEARS = 5       # 신저가 비교 기간(년)
SHOW_MONTHS = 12       # 페이지에서 볼 수 있는 계약 기간(개월)
REFRESH_MONTHS = 6     # 계약 후 이 기간까지는 매번 다시 받아 추가 신고·해제를 반영
PAGE_ROWS = 1000
WORKERS = 4
MAX_FAILS = 20         # 이만큼 실패하면 서버 장애로 보고 그날 수집을 멈춤
MAX_MINUTES = 240
ROOT = os.path.dirname(os.path.abspath(__file__))
RAW, OUT = os.path.join(ROOT, "raw"), os.path.join(ROOT, "site", "data")
FIELDS = ["ym", "apt", "name", "dong", "jibun", "built", "area", "d", "floor", "price", "kind", "cancelled", "seen"]
KST = timezone(timedelta(hours=9))

with open(os.path.join(ROOT, "region_codes.json"), encoding="utf-8") as f:
    REGIONS = json.load(f)
SIDO = {c: s for s, lst in REGIONS.items() for c, _ in lst}
GU = {c: n for lst in REGIONS.values() for c, n in lst}


def now():
    return datetime.now(KST).replace(tzinfo=None)


class FatalError(Exception):
    """인증키 문제. 사람이 고쳐야 함."""


class LimitError(Exception):
    """하루 호출 한도. 다음 날 이어서 받음."""


class FetchError(Exception):
    """일시 오류."""


KEY_HINT = ("인증키가 거부되었습니다. Secret 'DATA_GO_KR_KEY' 값과 '아파트 매매 실거래가 상세 자료' 활용신청 여부를 "
            "확인하세요. 방금 발급받은 키는 반영까지 시간이 걸릴 수 있습니다.")


def read_regions():
    codes = []
    with open(os.path.join(ROOT, "regions.txt"), encoding="utf-8-sig") as f:
        for line in f:
            want = " ".join(line.split("#")[0].split())
            if not want:
                continue
            hit = [c for s, lst in REGIONS.items() for c, n in lst
                   if want in ("전국", s, c) or (s + " " + n + " ").startswith(want + " ")]
            if not hit:
                raise SystemExit("regions.txt 의 '%s' 를 찾지 못했습니다. region_codes.json 의 이름대로 적어 주세요." % want)
            codes += [c for c in hit if c not in codes]
    if not codes:
        raise SystemExit("regions.txt 에 지역을 하나 이상 적어 주세요.")
    return codes


def month_list():
    t = now()
    cur = t.year * 12 + t.month - 1
    return ["%04d%02d" % (m // 12, m % 12 + 1) for m in range(cur - WINDOW_YEARS * 12 - SHOW_MONTHS, cur + 1)]


# ── API ──────────────────────────────────────────────
def check_error(text):
    if "LIMITED_NUMBER_OF_SERVICE_REQUESTS" in text or "<returnReasonCode>22<" in text:
        raise LimitError()
    if re.search(r"SERVICE_KEY|SERVICE_ACCESS_DENIED|PERMISSION_DENIED|DEADLINE_HAS_EXPIRED|UNREGISTERED|"
                 r"<returnReasonCode>(20|30|31|32)<", text):
        raise FatalError(KEY_HINT)


def http_get(code, ym, page, key):
    q = urllib.parse.urlencode({"serviceKey": key, "LAWD_CD": code, "DEAL_YMD": ym,
                                "pageNo": page, "numOfRows": PAGE_ROWS})
    req = urllib.request.Request(API_URL + "?" + q, headers={
        "User-Agent": "Mozilla/5.0 (compatible; singeoga-radar/2.0)", "Accept": "application/xml"})
    try:
        with urllib.request.urlopen(req, timeout=30) as r:
            return r.read()
    except urllib.error.HTTPError as e:
        text = (e.read() or b"").decode("utf-8", "replace")
        check_error(text)
        if e.code == 429:
            raise LimitError()
        if e.code in (401, 403):
            raise FatalError(KEY_HINT)
        raise FetchError("HTTP %d" % e.code)
    except (OSError, ValueError) as e:      # URL(인증키)이 로그에 남지 않게 종류만 기록
        raise FetchError("연결 실패 %s" % type(getattr(e, "reason", None) or e).__name__)


def parse(raw):
    text = raw.decode("utf-8", "replace")
    try:
        root = ET.fromstring(text)
    except ET.ParseError:
        check_error(text)
        if re.search(r"unauthorized|forbidden", text, re.I):
            raise FatalError(KEY_HINT)
        raise FetchError("응답 해석 실패")
    rc = (root.findtext(".//resultCode") or "").strip()
    if not rc or rc.strip("0"):
        check_error(text)
        raise FetchError("API 오류 %s" % rc[:10])
    return root.findall(".//item"), int((root.findtext(".//totalCount") or "0").strip() or 0)


def to_row(ym, it):
    g = lambda t: " ".join((it.findtext(t) or "").split())
    num = lambda s: int(s) if re.fullmatch(r"-?\d+", s) else ""
    return dict(ym=ym, apt=g("aptSeq") or "|".join((g("umdNm"), g("jibun"), g("aptNm"))), name=g("aptNm"),
                dong=g("umdNm"), jibun=g("jibun"), built=num(g("buildYear")), area=float(g("excluUseAr") or 0),
                d="%04d-%02d-%02d" % (int(g("dealYear")), int(g("dealMonth")), int(g("dealDay"))),
                floor=num(g("floor")), price=int(g("dealAmount").replace(",", "")), kind=g("dealingGbn"),
                cancelled=1 if g("cdealType") or g("cdealDay") else 0, seen="")


def fetch_month(code, ym, key, stop):
    items, page = [], 1
    while True:
        for attempt in range(4):
            if stop.is_set():
                raise FetchError("중지")
            try:
                got, total = parse(http_get(code, ym, page, key))
                break
            except FetchError:
                if attempt == 3:
                    raise
                stop.wait(1.5 * 2 ** attempt)
        items += got
        if len(items) >= total:
            return [to_row(ym, it) for it in items]
        if not got:         # 일부만 받은 달을 완료로 치면 가짜 신저가가 생김
            raise FetchError("%d건 중 %d건만 받음" % (total, len(items)))
        page += 1


# ── 저장 ──────────────────────────────────────────────
def load_region(code):
    folder, rows, meta = os.path.join(RAW, code), {}, {"fetched": {}}
    if os.path.exists(os.path.join(folder, "meta.json")):
        with open(os.path.join(folder, "meta.json"), encoding="utf-8") as f:
            meta = json.load(f)
        for fn in sorted(os.listdir(folder)):
            if fn.endswith(".csv"):
                with open(os.path.join(folder, fn), encoding="utf-8", newline="") as f:
                    for r in csv.DictReader(f):
                        r["area"], r["price"], r["cancelled"] = float(r["area"]), int(r["price"]), int(r["cancelled"])
                        r["floor"] = int(r["floor"]) if r["floor"] else ""
                        r["built"] = int(r["built"]) if r["built"] else ""
                        rows.setdefault(r["ym"], []).append(r)
    return rows, meta


def save_region(code, rows, meta, months):
    folder = os.path.join(RAW, code)
    os.makedirs(folder, exist_ok=True)
    rows = {m: v for m, v in rows.items() if m >= months[0]}
    meta["fetched"] = {m: v for m, v in sorted(meta["fetched"].items()) if m >= months[0]}
    years = {}
    for m in sorted(rows):
        years.setdefault(m[:4], []).extend(sorted(rows[m], key=lambda r: (r["d"], r["apt"], r["area"], r["price"], str(r["floor"]))))
    for fn in os.listdir(folder):
        if fn.endswith(".csv") and fn[:4] not in years:
            os.remove(os.path.join(folder, fn))
    for y, lst in years.items():
        with open(os.path.join(folder, y + ".csv"), "w", encoding="utf-8", newline="") as f:
            w = csv.DictWriter(f, FIELDS, lineterminator="\n")
            w.writeheader()
            w.writerows(lst)
    with open(os.path.join(folder, "meta.json"), "w", encoding="utf-8") as f:
        json.dump(meta, f, ensure_ascii=False, indent=0)


def needs_fetch(ym, at):
    m = int(ym[:4]) * 12 + int(ym[4:]) - 1 + REFRESH_MONTHS + 1
    return not at or at < "%04d-%02d-01" % (m // 12, m % 12 + 1)


def deal_key(r):
    return (r["apt"], r["area"], r["d"], r["floor"], r["price"])


def is_ready(meta, months):
    f = meta["fetched"]
    return bool(meta.get("first")) and bool(f) and all(m in f for m in months if m <= max(f))


def collect(codes, key):
    """수집하고 안내 문구를 돌려줍니다. 인증키 오류면 FatalError."""
    months, stop, fails, notice = month_list(), threading.Event(), 0, ""
    timer = threading.Timer(MAX_MINUTES * 60, stop.set)
    timer.daemon = True
    timer.start()
    stamp = now().strftime("%Y-%m-%dT%H:%M")
    # 이미 완성된 지역의 최신 신고부터 갱신하고, 남는 호출로 새 지역을 채움
    ordered = sorted(codes, key=lambda c: not os.path.exists(os.path.join(RAW, c, "meta.json")))
    fatal = None
    for i, code in enumerate(ordered):
        if stop.is_set():
            break
        rows, meta = load_region(code)
        todo = [m for m in reversed(months) if needs_fetch(m, meta["fetched"].get(m))]
        bad = 0
        with ThreadPoolExecutor(WORKERS) as ex:
            futs = {ex.submit(fetch_month, code, m, key, stop): m for m in todo}
            for f in as_completed(futs):
                m = futs[f]
                try:
                    got = f.result()
                except LimitError:
                    notice, bad = "하루 호출 한도에 닿아 나머지는 다음 날 이어서 받습니다.", bad + 1
                    stop.set()
                    continue
                except FatalError as e:
                    fatal, bad = e, bad + 1
                    stop.set()
                    continue
                except Exception as e:
                    bad += 1
                    if not stop.is_set():
                        fails += 1
                        print("  실패 %s %s: %s" % (code, m, e if isinstance(e, FetchError) else type(e).__name__))
                        if fails >= MAX_FAILS:
                            notice = "국토교통부 서버 응답이 불안정해 일부를 갱신하지 못했습니다."
                            stop.set()
                    continue
                old = {deal_key(r): r["seen"] for r in rows.get(m, [])}
                for r in got:   # 첫 수집분은 비워 두고, 그 뒤 처음 나타난 거래에만 발견일을 기록
                    r["seen"] = old.get(deal_key(r), stamp[:10] if meta.get("first") else "")
                rows[m] = got
                meta["fetched"][m] = stamp
        if all(m in meta["fetched"] for m in months):
            meta.setdefault("first", stamp)
            if not bad:
                meta["last"] = stamp
        save_region(code, rows, meta, months)
        print("[%d/%d] %s %s: %d개월 요청, 실패 %d, 거래 %d건" % (
            i + 1, len(ordered), SIDO[code], GU[code], len(todo), bad, sum(map(len, rows.values()))), flush=True)
    timer.cancel()
    if fatal:
        raise fatal
    if fails and not notice:
        notice = "일부 월을 갱신하지 못해 다음 실행 때 다시 받습니다."
    return notice


# ── 신저가 판정 ──────────────────────────────────────────
def years_before(d, n):
    return "%04d%s" % (int(d[:4]) - n, d[4:])


def analyze(deals, since, with_direct):
    """같은 단지·전용면적의 거래(계약일순)에서, 계약일 직전 5년의 모든 유효 거래보다 싼 거래를 찾음."""
    ok = [r for r in deals if not r["cancelled"] and (with_direct or r["kind"] != "직거래")]
    for r in ok:
        if r["d"] < since:
            continue
        start = years_before(r["d"], WINDOW_YEARS)
        prior = [p for p in ok if start <= p["d"] < r["d"]]
        if not prior:
            continue
        low = min(prior, key=lambda p: (p["price"], p["d"]))
        if r["price"] >= low["price"]:
            continue
        high = max(prior, key=lambda p: p["price"])
        span = (date.fromisoformat(r["d"]) - date.fromisoformat(prior[0]["d"])).days / 365.25
        yield r, low, high, len(prior), round(span, 1)


def dump(name, obj):
    with open(os.path.join(OUT, name), "w", encoding="utf-8") as f:
        json.dump(obj, f, ensure_ascii=False, separators=(",", ":"))


def build(codes, notice):
    months, t = month_list(), now()
    m = t.year * 12 + t.month - 1 - SHOW_MONTHS
    since = "%04d-%02d-%02d" % (m // 12, m % 12 + 1, min(t.day, 28))
    shutil.rmtree(OUT, ignore_errors=True)
    os.makedirs(OUT)
    regions, by_sido, last, scanned = [], {}, [], 0
    for code in codes:
        rows, meta = load_region(code)
        ready, n = is_ready(meta, months), sum(map(len, rows.values()))
        regions.append(dict(code=code, sido=SIDO[code], name=GU[code], ready=ready, deals=n,
                            have=len(meta["fetched"]), need=len(months)))
        if not ready:
            continue
        last.append(meta.get("last") or meta["first"])
        scanned += n
        groups, hist = {}, {}
        for ym in sorted(rows):
            for r in rows[ym]:
                groups.setdefault((r["apt"], int(r["area"])), []).append(r)
        for (apt, a), deals in groups.items():
            deals.sort(key=lambda r: r["d"])
            for direct in (0, 1):
                for r, low, high, cnt, span in analyze(deals, since, direct):
                    g = "%s~%d" % (apt, a)
                    by_sido.setdefault(SIDO[code], []).append(dict(
                        c=code, g=g, x=direct, name=r["name"], dong=r["dong"], jibun=r["jibun"], built=r["built"],
                        area=r["area"], floor=r["floor"], d=r["d"], price=r["price"], kind=r["kind"],
                        low=low["price"], lowDate=low["d"], high=high["price"], highDate=high["d"], n=cnt, span=span,
                        seen=r["seen"]))
                    hist[g] = [[p["d"], p["price"], p["floor"], p["area"],
                                2 if p["cancelled"] else 1 if p["kind"] == "직거래" else 0] for p in deals]
        dump("h-%s.json" % code, hist)
    sidos = []
    for s in dict.fromkeys(SIDO[c] for c in codes):
        sidos.append(dict(name=s, file="s-%s.json" % [c for c in codes if SIDO[c] == s][0][:2]))
        dump(sidos[-1]["file"], by_sido.get(s, []))
    dump("index.json", dict(updated=min(last) if last else "", notice=notice, scanned=scanned, sidos=sidos, regions=regions))
    ready = sum(r["ready"] for r in regions)
    print("완성된 지역 %d/%d, 거래 %d건 비교" % (ready, len(codes), scanned))
    zero = [r["name"] for r in regions if r["ready"] and not r["deals"]]
    if zero:
        print("::warning::거래가 0건인 지역이 있습니다. 코드가 바뀌었는지 확인하세요: " + ", ".join(zero))


def main():
    key = "".join((os.environ.get("DATA_GO_KR_KEY") or "").split())
    if not key:
        sys.exit("::error::Secret 'DATA_GO_KR_KEY' 가 없습니다. 저장소 Settings > Secrets and variables > Actions 에 추가하세요.")
    if "%" in key:          # 포털의 Encoding 키를 넣어도 되게 함
        key = urllib.parse.unquote(key)
    codes = read_regions()
    try:
        notice = collect(codes, key)
    except FatalError as e:
        sys.exit("::error::" + str(e))
    build(codes, notice)


if __name__ == "__main__":
    main()
