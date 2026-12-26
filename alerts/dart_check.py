"""
📋 국내 공시 점검 (DART 오픈API) — lt_alert.py가 메시지에 나오는 국내 종목에만 붙이는 표시 전용 기능.
매수 판정·가치 점수에는 쓰지 않습니다.

  · 키는 환경 변수 DART_API_KEY(GitHub Secret)에서만 읽습니다. 요청 주소에 키가 들어가므로
    통신 오류의 원문은 절대 출력하거나 다시 던지지 않고, 아래의 고정 문구(DartError)로만 바꿉니다.
  · 어떤 오류가 나도 밖으로 예외를 던지지 않습니다 (공시 때문에 알림이 멈추지 않게).
  · 공시 '제목'으로만 가려냅니다. 본문에만 적힌 내용(예: 감사보고서 안의 의견 거절)은 잡지 못합니다.
"""
import html, io, os, re, time, zipfile
import xml.etree.ElementTree as ET
from datetime import timedelta

API = "https://opendart.fss.or.kr/api/"
VIEW = "https://dart.fss.or.kr/dsaf001/main.do?rcpNo="
DAYS = 90                          # 최근 며칠 공시를 볼지
MAX_SHOW = 5                       # 종목당 표시할 최대 공시 수 (심각 먼저, 최신 순)
MAX_PAGES = 30                     # 한 종목에서 넘겨 볼 최대 쪽수 (쪽당 100건)
MAX_SECONDS = 180                  # 공시 조회 전체에 쓰는 최대 시간 (알림이 늦어지지 않게)
MAX_FAILS = 3                      # 연속으로 이만큼 실패하면 나머지는 조회하지 않음

# 제목에서 띄어쓰기·가운뎃점 등을 뺀 뒤 비교
SERIOUS = re.compile(r"횡령|배임|상장적격성실질심사|상장폐지|거래정지|의견거절|회생절차")
CAUTION = re.compile(r"유상증자|유무상증자|전환사채|신주인수권부사채|감자|소송|불성실공시")
RESOLVED = re.compile(r"거래정지(기간)?해제|회생절차(조기)?종결|상장적격성실질심사대상(여부)?제외")   # 풀린 소식은 ⛔ 대신 ⚠️
SUBSIDIARY = re.compile(r"종속회사|자회사")             # 보유 회사 자신이 아니라 자회사에서 생긴 일
BOND_NOT_ISSUE = re.compile(r"사채.*(취득|매도|소각)")                                           # 사채를 되사거나 파는 공시는 '발행'이 아님

STATUS = {"010": "등록되지 않은 키", "011": "사용할 수 없는 키", "012": "접근이 막힌 IP", "020": "요청 한도 초과",
          "800": "DART 점검 중", "901": "키 사용 기간 만료"}


class DartError(Exception):
    """고정 문구만 담는 오류 (주소·키가 섞이지 않음)"""


def is_kr(t):
    return str(t).upper().endswith((".KS", ".KQ"))


def classify(title):
    """공시 제목 → '⛔' / '⚠️' / None"""
    s = re.sub(r"[\W_]+", "", title)
    rest = RESOLVED.sub("", s)
    if SERIOUS.search(rest):
        return "⛔"
    if rest != s:
        return "⚠️"
    m = CAUTION.search(rest)
    if m and "사채" in m.group() and BOND_NOT_ISSUE.search(rest):
        m = CAUTION.search(re.sub(r"전환사채|신주인수권부사채", "", rest))
    return "⚠️" if m else None


class DartChecker:
    def __init__(self, now, key=None, get=None):
        self._key = (os.environ.get("DART_API_KEY", "") if key is None else key).strip()
        self._get = get
        self.end, self.start = now.date(), now.date() - timedelta(days=DAYS)
        self.reason = ""                    # 마지막 실패 이유 (고정 문구)
        self._corps, self._dead, self._fails = None, False, 0
        self._deadline = None
        self._memo = {}
        self._hits = {}                     # 조회에 성공한 종목만 담김

    def __repr__(self):
        return "<DartChecker>"

    # ── 통신 ──
    def _request(self, path, **params):
        if time.monotonic() > self._deadline:
            raise DartError("조회 시간 초과")
        res, why = None, "연결 실패"
        try:
            get = self._get
            if get is None:
                import requests
                get = requests.get
            res = get(API + path, params=dict(params, crtfc_key=self._key), timeout=(5, 20), allow_redirects=False)
            if res.status_code != 200:
                res, why = None, f"HTTP {int(res.status_code)}"
        except Exception:                   # 오류 원문에는 키가 든 주소가 있으므로 버림
            res = None
        if res is None:
            raise DartError(why)            # except 밖에서 던져 원래 오류가 딸려 가지 않게 함
        return res

    @staticmethod
    def _status_error(code):
        code = str(code or "")
        if not re.fullmatch(r"\d{3}", code):
            return DartError("응답 형식 오류")
        return DartError(f"{STATUS.get(code, 'DART 오류')} · 코드 {code}")

    def _load_corps(self):
        """종목코드 → DART 고유번호"""
        body = self._request("corpCode.xml").content
        if not body.startswith(b"PK"):      # 정상이면 zip, 오류면 짧은 XML
            m = re.search(rb"<status>(\d{3})</status>", body[:2000])
            raise self._status_error(m.group(1).decode() if m else "")
        out = {}
        with zipfile.ZipFile(io.BytesIO(body)) as z:
            root = ET.fromstring(z.read(z.namelist()[0]))
        for x in root.iter("list"):
            stock, corp = (x.findtext("stock_code") or "").strip().upper(), (x.findtext("corp_code") or "").strip()
            if stock and corp:
                mod = (x.findtext("modify_date") or "").strip()
                if stock not in out or mod > out[stock][0]:
                    out[stock] = (mod, corp)
        if not out:
            raise DartError("응답 형식 오류")
        return {k: v[1] for k, v in out.items()}

    def _filings(self, corp):
        """최근 DAYS일 공시 전체 (정정된 공시는 최종본만)"""
        rows, page, total = [], 1, 1
        while page <= total:
            if page > MAX_PAGES:
                raise DartError("공시가 너무 많음")
            js = self._request("list.json", corp_code=corp, bgn_de=f"{self.start:%Y%m%d}", end_de=f"{self.end:%Y%m%d}",
                               last_reprt_at="Y", page_no=page, page_count=100).json()
            st = js.get("status")
            if st == "013":                 # 조회된 자료 없음 = 정상
                break
            if st != "000":
                raise self._status_error(st)
            rows += js["list"]
            total = int(js["total_page"])
            page += 1
        return rows

    # ── 종목별 결과 ──
    def _check(self, t):
        """→ [(등급, 날짜, 제목, 접수번호)] / 실패하면 DartError"""
        if not self._key:
            raise DartError("DART_API_KEY 없음")
        if self._deadline is None:
            self._deadline = time.monotonic() + MAX_SECONDS
        if self._corps is None:
            try:
                self._corps = self._load_corps()
            except Exception:
                self._dead = True           # 회사 목록이 없으면 다른 종목도 조회할 수 없음
                raise
        code = str(t).upper().rsplit(".", 1)[0]
        corp = self._corps.get(code) or self._corps.get(code[:5] + "0")      # 우선주는 보통주의 회사로
        if not corp:
            return None
        hits = []
        for r in self._filings(corp):
            title = " ".join(str(r["report_nm"]).split())
            mark = classify(title)
            if mark:
                no, dt = str(r["rcept_no"]), str(r["rcept_dt"])
                if not (re.fullmatch(r"\d{14}", no) and re.fullmatch(r"\d{8}", dt)):
                    raise DartError("응답 형식 오류")
                hits.append((mark, dt, title, no))
        hits.sort(key=lambda h: h[3], reverse=True)
        hits.sort(key=lambda h: h[0] != "⛔")
        return hits

    def line(self, t):
        """메시지에 붙일 문구 (국내 종목이 아니면 빈칸). 예외를 던지지 않음"""
        if not is_kr(t):
            return ""
        if t not in self._memo:
            self._memo[t] = self._line(t)
        return self._memo[t]

    def _line(self, t):
        fail = "\n   📋 공시 확인 안 됨"
        if self._dead:
            return fail
        try:
            hits = self._check(t)
            self._fails = 0
        except Exception as e:
            self.reason = str(e) if isinstance(e, DartError) else "응답 형식 오류"
            self._fails += 1
            if self._fails >= MAX_FAILS or not self._key:
                self._dead = True
            return fail
        self._hits[t] = hits or []
        if hits is None:
            return fail + " (DART 회사 목록에 없음)"
        if not hits:
            return "\n   📋 주의 공시 없음"
        n = sum(h[0] == "⛔" for h in hits)
        cnt = " · ".join(x for x in (f"⛔ 심각 {n}건" if n else "", f"⚠️ 주의 {len(hits) - n}건" if len(hits) > n else "") if x)
        out = f"\n   📋 공시 {cnt}"
        for h in hits[:MAX_SHOW]:
            out += self.link(h)
        if len(hits) > MAX_SHOW:
            out += f"\n   … 외 {len(hits) - MAX_SHOW}건"
        return out

    @staticmethod
    def link(hit):
        mark, dt, title, no = hit
        sub = "(자회사 공시) " if SUBSIDIARY.search(re.sub(r"\s+", "", title)) else ""
        title = title if len(title) <= 80 else title[:79] + "…"
        return f'\n   {mark} {dt[4:6]}/{dt[6:]} {sub}<a href="{VIEW}{no}">{html.escape(title)}</a>'

    def serious(self, t):
        """⛔ 공시 목록 (최신 순) / 조회 실패면 None. 예외를 던지지 않음"""
        self.line(t)
        hits = self._hits.get(t)
        return None if hits is None else [h for h in hits if h[0] == "⛔"]

    def note(self):
        """메시지 맨 아래 안내 한 줄 (국내 종목을 하나도 안 봤으면 빈칸)"""
        if not self._memo:
            return ""
        s = f"공시는 DART 최근 {DAYS}일 제목 기준이에요 (본문 내용은 직접 확인 · 판정에는 반영 안 함)."
        return s + (f" 조회 실패 이유: {self.reason}" if self.reason else "")
