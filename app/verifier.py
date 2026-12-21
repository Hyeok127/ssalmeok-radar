from __future__ import annotations

import hashlib
import re
from datetime import date, timedelta
from typing import Any, Optional
from urllib.parse import parse_qsl, urlencode, urljoin, urlparse, urlunparse

TRACKING_PARAMS = {
    "utm_source", "utm_medium", "utm_campaign", "utm_term", "utm_content",
    "fbclid", "gclid", "ref", "from", "NaPm", "n_media", "n_query",
    "fromRss", "trackingCode", "rp_apply_refresh", "od", "po", "category", "groupCd",
}

HARD_CLOSED_PATTERNS = [
    "종료된 이벤트", "마감되었습니다", "응모가 마감", "응답을 더 이상 받지",
    "선착순 마감", "설문이 종료", "접수 마감", "이미 종료", "이벤트 종료",
    "신청이 마감", "모집이 마감", "sold out", "종료되었습니다",
]

NON_EVENT_TITLE_PATTERNS = [
    "당첨자 발표", "당첨 발표", "수상자 발표", "수상작 발표", "최종수상작",
    "우수상 수상", "당첨자 안내", "선정자 발표", "교육정보", "육성과정",
    "약관 개정", "위젯 추가 안내", "사칭 피싱", "셀프 체험단 안내",
    "심층분석", "컨퍼런스", "세미나", "반값여행", "고향사랑기부제",
    "채용 공고", "인사발령", "개장일은", "주차 어디에", "가볼 만한 곳",
    "연금 수령의 기술", "고입 일정", "달성!", "개관)", "활용사업",
    "스토리앤체험단", "이벤트 코리아", "이벤트 둘러보기",
]

HARD_BARRIER_PATTERNS = [
    ("본인인증 필수", ["본인인증", "휴대폰 인증", "pass 인증", "niceid", "kmcert", "아이핀 인증"]),
    ("결제/유료/구매평 조건", [
        "결제 필수", "유료 참여", "구매 인증 필수", "영수증 필수",
        "구매평", "당일구매", "구매수량", "페이백", "쿠팡리뷰",
        "신용카드 발급", "카드 발급", "보험 상담", "대출 상담",
    ]),
    ("앱 설치 강제", ["앱에서만 참여", "앱 설치 필수", "앱 다운로드 필수"]),
]

LOGIN_REJECT_PATTERNS = [
    "회원가입 후 참여", "로그인 후 참여", "회원만 참여 가능", "회원 전용 이벤트",
]

SNS_PATTERNS = [
    "팔로우", "리그램", "인스타", "친구 태그", "친구소환", "유튜브 구독",
    "좋아요", "댓글 이벤트", "카카오 채널", "카카오톡 채널", "틱톡", "릴스",
]

BLOG_EXP_PATTERNS = [
    "블로그", "포스팅", "리뷰 작성", "체험단", "기자단", "릴스", "네이버 클립", "방문형", "배송형",
]

DELIVERY_PATTERNS = [
    "재택", "배송", "택배", "제품형", "제품/배송", "무료배송", "전국",
]

OTHER_REGION_PREFIXES = [
    "부산", "대구", "인천", "광주", "대전", "울산", "세종", "강원", "충북", "충남", "충청",
    "전북", "전남", "전라", "경북", "경남", "경상", "통영", "제주", "서귀포", "창원", "천안", "청주", "전주",
    "포항", "김해", "진주", "원주", "춘천", "강릉", "여수", "순천", "목포", "익산",
    "군산", "안동", "구미", "경주", "경산", "아산", "서산", "부천", "일산", "고양",
    "파주", "김포", "시흥", "안산", "평택", "화성", "동탄", "성남", "분당", "판교",
    "용인", "남양주", "의정부", "하남", "미사", "구리", "안양", "광명", "이천", "오산",
    "군포", "의왕", "과천", "여주", "양평", "포천", "양주", "서울", "강남", "홍대",
    "마포", "송파", "영등포", "관악", "강서", "노원", "성수", "건대", "신촌", "잠실",
    "종로", "중구", "강동", "동작", "광화문", "삼성역", "목동", "구파발", "명동",
    "이태원", "압구정", "청담", "신사", "역삼", "선릉", "여의도", "합정", "연남",
    "망원", "혜화", "대학로", "왕십리", "천호", "사당", "동대문", "을지로", "서면",
    "해운대", "동성로", "상무", "부평", "송도", "상일동", "고덕", "신림", "당산",
    "보라매", "구로", "가산", "위례", "다산", "배곧", "청라", "검단",
]

FORM_HOST_MAP = [
    ("docs.google.com/forms", "google_form", "구글폼"),
    ("forms.gle", "google_form", "구글폼"),
    ("form.naver.com", "naver_form", "네이버폼"),
    ("naver.me", "naver_form", "네이버폼"),
    ("m.site.naver.com", "naver_form", "네이버폼"),
    ("moaform.com", "moaform", "모아폼"),
    ("walla.my", "walla", "왈라"),
    ("typeform.com", "typeform", "타입폼"),
    ("tally.so", "tally", "탈리폼"),
]

GENERIC_PLACEHOLDER_TITLES = {
    "campaign", "event", "상세보기", "더보기", "자세히 보기", "참여하기", "응모하기",
    "스토리앤체험단", "이벤트 모아보기", "이벤트 둘러보기",
}


def normalize_url(url: str, base_url: str = "") -> str:
    raw = (url or "").strip()
    if not raw:
        return ""
    if raw.startswith("//"):
        raw = "https:" + raw
    elif base_url and not raw.startswith(("http://", "https://")):
        raw = urljoin(base_url, raw)
    parsed = urlparse(raw)
    if parsed.scheme not in ("http", "https"):
        return ""
    qs = [(k, v) for k, v in parse_qsl(parsed.query, keep_blank_values=False) if k not in TRACKING_PARAMS]
    qs.sort()
    netloc = parsed.netloc.lower()
    path = parsed.path.rstrip("/") or "/"
    return urlunparse((parsed.scheme, netloc, path, "", urlencode(qs), ""))


def make_item_id(canonical_url: str) -> str:
    return "ev_" + hashlib.sha1(canonical_url.encode("utf-8")).hexdigest()[:12]


def clean_text(text: str) -> str:
    return re.sub(r"\s+", " ", (text or "")).strip()


def polish_title(raw_title: str) -> str:
    """Clean noisy site badges, view counters, trailing date ranges, and duplicated phrases."""
    t = clean_text(raw_title)
    if not t:
        return ""

    # Strip leading noisy badges/prefixes repeatedly
    lead_patterns = [
        r"^(?:NEW|HOT|🔥|⏰|✅|💫|💙|🎁|⭐|★)+\s*",
        r"^(?:\d{1,3}\s*일\s*남음|오늘\s*마감|오늘마감|마감임박|마감)\s*",
        r"^(?:설문/투표|이\s*벤\s*트\s*[｜|])\s*",
        r"^(?:b\s+)?(?:방문형|배송형|제품)\s*(?:블로그|릴스|인스타(?:\+릴스)?|클립)?\s*(?:모집\s*\d+\s*명)?\s*",
    ]
    for _ in range(4):
        prev = t
        for pat in lead_patterns:
            t = re.sub(pat, "", t, flags=re.IGNORECASE).strip()
        if t == prev:
            break

    # Strip trailing metadata clutter (dates, apply counts, view counts, points)
    trail_patterns = [
        r"\s+(?:D\s*-\s*day|D\s*-)\s*\d+.*$",
        r"\s+(?:오늘\s*마감|오늘마감|\d{1,3}\s*일\s*남음).*$",
        r"\s+신청\s*\d+\s*(?:명)?\s*/\s*(?:모집\s*)?\d+\s*명?.*$",
        r"\s+모집\s*\d{1,2}\.\d{1,2}\s*~.*$",
        r"\s+20\d{2}\.\d{1,2}\.\d{1,2}\s*~.*$",
        r"\s+~\s*\d{1,2}[./]\d{1,2}.*$",
        r"\s+\d{1,3}(?:,\d{3})+\s+\d{1,4}(?:\s+20\d{2}.*)?$",
        r"\s+P\s*\d{1,3}(?:,\d{3})*\s*P$",
        r"\s+(?:HOT|NEW)$",
    ]
    for pat in trail_patterns:
        t = re.sub(pat, "", t, flags=re.IGNORECASE).strip()

    # Deduplicate consecutive repeated long phrases (e.g. "상품명 A 상품명 A 1개")
    words = t.split()
    if len(words) >= 6:
        for span in range(min(10, len(words) // 2), 2, -1):
            for i in range(0, len(words) - 2 * span + 1):
                if words[i : i + span] == words[i + span : i + 2 * span]:
                    words = words[: i + span] + words[i + 2 * span :]
                    t = " ".join(words)
                    break
            else:
                continue
            break

    # Trim dangling punctuation/ellipsis
    t = re.sub(r"[\s·\-–|]+$", "", t).strip()
    if len(t) > 95:
        t = t[:92].rstrip() + "…"
    return t


def title_tokens(title: str) -> set[str]:
    cleaned = re.sub(r"[^0-9a-zA-Z가-힣\s]", " ", (title or "").lower())
    return {t for t in cleaned.split() if len(t) >= 2}


def jaccard_similarity(a: set[str], b: set[str]) -> float:
    if not a or not b:
        return 0.0
    return len(a & b) / len(a | b)


def detect_form_type(url: str, body_text: str = "") -> tuple[str, Optional[str]]:
    target = f"{url} {body_text[:1500]}".lower()
    for host_pat, ftype, label in FORM_HOST_MAP:
        if host_pat in target:
            return ftype, label
    return "web", None


def extract_prize_and_value(text: str, kind: str = "경품·설문") -> tuple[str, int]:
    t = clean_text(text)
    if not t:
        return "", 0

    # Ignore total contest prize pools like "총상금 800만원" or "3,938억 원"
    safe_t = re.sub(r"(?:총\s*상금|상금\s*총|총\s*규모)\s*\d[\d,\s]*(?:만|억)?\s*원?", "", t)
    safe_t = re.sub(r"\d[\d,\s]*억\s*원?", "", safe_t)

    m_man = re.search(
        r"(\d{1,2})\s*만\s*원(?:\s*(?:상당|이용권|식사권|상품권|자유이용권|포인트|기프티콘|권))?",
        safe_t,
    )
    m_won = re.search(
        r"(\d{1,3}(?:,\d{3})+|\d{4,5})\s*원(?:\s*(?:상당|이용권|식사권|상품권|기프티콘|쿠폰|권))?",
        safe_t,
    )

    prize_hits: list[str] = []
    est_val = 0

    if m_man:
        v = int(m_man.group(1)) * 10000
        if v <= 100000:
            est_val = v
            prize_hits.append(m_man.group(0))
    elif m_won:
        v = int(m_won.group(1).replace(",", ""))
        if 1000 <= v <= 100000:
            est_val = v
            prize_hits.append(m_won.group(0))

    keyword_prizes = [
        ("스타벅스 아메리카노", 4500, ["스타벅스 아메리카노", "스벅 아메리카노", "스벅 아아", "스타벅스 커피"]),
        ("스타벅스 기프티콘", 5000, ["스타벅스", "스벅"]),
        ("네이버페이 포인트", 5000, ["네이버페이", "네페"]),
        ("올리브영 기프트카드", 10000, ["올리브영"]),
        ("치킨 기프티콘", 22000, ["치킨", "bhc", "교촌", "굽네", "bbq"]),
        ("배달의민족 상품권", 10000, ["배달의민족", "배민"]),
        ("편의점 모바일상품권", 3000, ["cu ", "gs25", "세븐일레븐", "편의점"]),
        ("모바일 상품권", 10000, ["신세계상품권", "신세계 상품권", "롯데 상품권", "문화상품권", "모바일 상품권", "상품권"]),
        ("커피 기프티콘", 4500, ["메가커피", "컴포즈", "이디야", "투썸", "커피 쿠폰", "커피 기프티콘", "아메리카노"]),
        ("무료 게임/앱", 15000, ["에픽게임즈", "에픽 스토어", "일시 무료", "무료 배포"]),
        ("모바일 기프티콘", 5000, ["기프티콘", "기프티쇼", "모바일 쿠폰"]),
        ("무료 식사·체험권", 30000, ["식사이용권", "식사권", "자유이용권", "촬영권", "무료 체험", "무료응모"]),
    ]
    low = safe_t.lower()
    for label, val, pats in keyword_prizes:
        if any(p in low for p in pats):
            if label not in prize_hits:
                prize_hits.append(label)
            if est_val == 0:
                est_val = val
            break

    if est_val == 0:
        est_val = 20000 if kind == "체험단" else 5000

    return " · ".join(prize_hits[:2]), min(est_val, 100000)


def _resolve_month_day(month: int, day: int, today: date) -> Optional[date]:
    try:
        cand = date(today.year, month, day)
    except ValueError:
        return None
    if (today - cand).days > 180:
        try:
            return date(today.year + 1, month, day)
        except ValueError:
            return None
    return cand


def extract_dates(text: str, today: Optional[date] = None) -> tuple[Optional[str], Optional[str]]:
    t = clean_text(text)
    today = today or date.today()
    due_dt: Optional[date] = None
    ann_dt: Optional[date] = None

    # D-N, D - N, D-day N, N일 남음
    m_d = re.search(
        r"(?:D\s*-\s*day\s*(\d{1,3})|D\s*-\s*(\d{1,3})|(\d{1,3})\s*일\s*남음)",
        t,
        re.IGNORECASE,
    )
    if m_d:
        days = int(m_d.group(1) or m_d.group(2) or m_d.group(3))
        if 0 <= days <= 365:
            due_dt = today + timedelta(days=days)
    elif any(k in t for k in ["D-DAY", "오늘 마감", "오늘마감"]):
        due_dt = today

    # Explicit announce date (allow spaces like "12. 28.")
    m_ann = re.search(
        r"(?:발표|당첨자\s*발표)[^\d]{0,12}(?:(20\d{2})\s*[.\-/]\s*)?(\d{1,2})\s*[.\-/]\s*(\d{1,2})",
        t,
    )
    if m_ann:
        y = int(m_ann.group(1)) if m_ann.group(1) else None
        mo, da = int(m_ann.group(2)), int(m_ann.group(3))
        if y:
            try:
                ann_dt = date(y, mo, da)
            except ValueError:
                pass
        else:
            ann_dt = _resolve_month_day(mo, da, today)

    # Explicit due date (~ YYYY.MM.DD or ~ 12. 14. or ~ 12/27)
    if not due_dt:
        m_range = re.search(
            r"~\s*(?:(20\d{2})\s*[.\-/]\s*)?(\d{1,2})\s*[.\-/]\s*(\d{1,2})",
            t,
        )
        if m_range:
            y = int(m_range.group(1)) if m_range.group(1) else None
            mo, da = int(m_range.group(2)), int(m_range.group(3))
            if y:
                try:
                    due_dt = date(y, mo, da)
                except ValueError:
                    pass
            else:
                due_dt = _resolve_month_day(mo, da, today)

    if not due_dt:
        m_close = re.search(
            r"(?:(20\d{2})\s*[.\-/]\s*)?(\d{1,2})\s*[.\-/]\s*(\d{1,2})\s*(?:일|새벽|오후|오전|\d{1,2}시)?\s*(?:까지|마감)",
            t,
        )
        if m_close:
            y = int(m_close.group(1)) if m_close.group(1) else None
            mo, da = int(m_close.group(2)), int(m_close.group(3))
            if y:
                try:
                    due_dt = date(y, mo, da)
                except ValueError:
                    pass
            else:
                due_dt = _resolve_month_day(mo, da, today)

    return (
        due_dt.isoformat() if due_dt else None,
        ann_dt.isoformat() if ann_dt else None,
    )


def extract_hint(text: str, form_label: Optional[str] = None) -> str:
    t = clean_text(text)
    hints: list[str] = []

    m_ans = re.search(r"(?:정답|퀴즈\s*정답|힌트)\s*[:：]\s*([^|\n·]{2,60})", t)
    if m_ans:
        hints.append(f"정답/힌트: {m_ans.group(1).strip()}")

    m_cnt = re.search(r"(?:추첨|선착순|모집)\s*(\d{1,5})\s*(?:명|분)", t)
    if m_cnt:
        hints.append(m_cnt.group(0))

    if form_label:
        hints.append(f"{form_label} 간편 제출")
    elif "초성퀴즈" in t or "OX퀴즈" in t.upper() or "퀴즈" in t:
        hints.append("퀴즈 응모")
    elif "설문" in t or "만족도" in t or "인식조사" in t:
        hints.append("설문 응답 후 연락처 입력")

    return " · ".join(hints[:3])


def evaluate_candidate(
    raw: dict[str, Any],
    settings: dict[str, str],
) -> dict[str, Any]:
    """
    3-Stage Qualification Gate:
      1. Alive / not expired / not closed / not announcement or paid deal
      2. Barrier check (no auth/payment/purchase-review/app-only; strict region check)
      3. Structured extraction & title polishing
    """
    today = date.today()
    raw_title = clean_text(raw.get("title", ""))
    snippet = clean_text(raw.get("snippet", ""))
    url = normalize_url(raw.get("url", ""), raw.get("base_url", ""))
    canonical_url = normalize_url(raw.get("canonical_url") or url)
    combined = f"{raw_title} {snippet}"
    low = combined.lower()
    title_low = raw_title.lower()

    kind = raw.get("kind") or "경품·설문"
    sub_tag = raw.get("sub_tag") or "이벤트"
    src = raw.get("src") or "수집원"
    track = raw.get("track") or ""

    form_type, form_label = detect_form_type(canonical_url, combined)
    if form_label and kind == "경품·설문":
        sub_tag = form_label

    # Extract fields BEFORE polishing title (so dates/counts inside raw title are captured!)
    prize, est_val = extract_prize_and_value(combined, kind)
    if raw.get("prize"):
        prize = clean_text(raw["prize"])
    if raw.get("estimated_value"):
        est_val = min(int(raw["estimated_value"]), 100000)

    due_date, announce_date = extract_dates(combined, today)
    if raw.get("due_date"):
        due_date = raw["due_date"]
    if raw.get("announce_date"):
        announce_date = raw["announce_date"]

    hint = clean_text(raw.get("hint", "")) or extract_hint(combined, form_label)
    clean_display_title = polish_title(raw_title)

    exclude_kws = [k.strip().lower() for k in settings.get("exclude_keywords", "").split(",") if k.strip()]

    status = "active"
    reject_reason = ""
    confidence = 78

    # Stage 1: Sanity, non-event noise, & expiration
    if not canonical_url or len(clean_display_title) < 5 or clean_display_title.lower() in GENERIC_PLACEHOLDER_TITLES:
        status = "rejected"
        reject_reason = "유효하지 않거나 비어있는 제목"
    elif re.match(r"^[가-힣A-Za-z]+\s+\d{1,2}\.\d{1,2}\s*마감$", raw_title):
        status = "rejected"
        reject_reason = "배지/날짜만 있는 링크"
    elif any(p in title_low for p in NON_EVENT_TITLE_PATTERNS):
        status = "rejected"
        reject_reason = "당첨발표·공지·일반기사 제외"
    elif any(p in low for p in HARD_CLOSED_PATTERNS):
        status = "expired"
        reject_reason = "조기 마감/종료 문구 감지"
    elif due_date:
        try:
            d_obj = date.fromisoformat(due_date)
            if d_obj < today:
                status = "expired"
                reject_reason = f"마감일 경과 ({due_date})"
        except ValueError:
            due_date = None

    # Community board strict free-only check (block paid product hotdeals like 975,800원)
    if status == "active" and track == "community":
        free_signals = ["무료", "0원", "공짜", "기프티콘", "설문", "퀴즈", "이벤트", "선착순", "응모", "쿠폰", "증정", "페이왕"]
        has_price_in_title = bool(re.search(r"[1-9]\d{0,2}(?:,\d{3})+\s*원|[1-9]\d{3,6}\s*원", raw_title))
        has_strong_free = any(s in title_low for s in ["무료", "0원", "공짜", "기프티콘", "설문", "퀴즈", "추첨", "응모"])
        if not any(s in title_low for s in free_signals):
            status = "rejected"
            reject_reason = "커뮤니티 무료/이벤트 키워드 없음"
        elif has_price_in_title and not has_strong_free:
            status = "rejected"
            reject_reason = "유료 상품 핫딜 제외"

    # Public RSS strict title check (require actual event/survey/quiz intent in title OR direct form URL)
    if status == "active" and track == "public_rss":
        pub_title_signals = [
            "이벤트", "event", "설문", "만족도", "인식조사", "퀴즈", "기프티콘",
            "추첨", "경품", "구독자", "응모", "챌린지", "자랑", "투표", "밸런스게임", "check day",
        ]
        is_direct_form = form_type in ("google_form", "naver_form", "moaform", "walla")
        if not is_direct_form and not any(sig in title_low for sig in pub_title_signals):
            status = "rejected"
            reject_reason = "공공 일반 홍보/정보글 (제목에 이벤트·설문 없음)"

    # Google News strict filter (skip meta news articles about AI/Christmas unless actual event)
    if status == "active" and track == "search":
        if not any(s in title_low for s in ["이벤트", "설문", "만족도", "퀴즈", "기프티콘", "쿠폰", "추첨", "패널", "투표", "체험"]):
            status = "rejected"
            reject_reason = "일반 뉴스 기사 제외"
        elif any(s in title_low for s in ["ai 비서", "크리스마스", "동문 네트워크"]):
            status = "rejected"
            reject_reason = "비참여형 기사 제외"

    # Stage 2: Hard barriers
    if status == "active":
        for label, pats in HARD_BARRIER_PATTERNS:
            if any(p in low for p in pats):
                status = "rejected"
                reject_reason = label
                break

    if status == "active":
        for kw in exclude_kws:
            if kw and kw in low:
                status = "rejected"
                reject_reason = f"제외 키워드 감지 ({kw})"
                break

    if status == "active" and kind == "경품·설문":
        if any(p in low for p in LOGIN_REJECT_PATTERNS):
            status = "rejected"
            reject_reason = "회원가입/로그인 강제"

    # Region filter for 체험단
    regions = [r.strip() for r in settings.get("regions", "수원").split(",") if r.strip()]
    if status == "active" and kind == "체험단":
        is_target_region = any(r in raw_title for r in regions)
        is_delivery = any(d in raw_title for d in DELIVERY_PATTERNS)
        has_other_region = any(other in raw_title for other in OTHER_REGION_PREFIXES if other not in regions)
        has_non_target_visit_pattern = (
            ("방문형" in raw_title or bool(re.search(r"\[[^\]]*(?:시|구|군|동|읍)/[^\]]+\]", raw_title))
             or bool(re.search(r"[가-힣]{2,4}역(?:\s|$)", raw_title)))
            and not is_target_region
        )
        if is_target_region:
            sub_tag = f"{regions[0]}방문" if not is_delivery else "배송형"
            confidence += 12
        elif is_delivery and not has_other_region and not has_non_target_visit_pattern:
            sub_tag = "배송형"
            confidence += 8
        elif has_other_region or has_non_target_visit_pattern:
            status = "rejected"
            reject_reason = f"대상 지역 외 방문형 ({regions[0]}/배송형만 통과)"
        else:
            sub_tag = "전국·제품"
            confidence += 4

    # Barrier flags (soft)
    barriers: list[str] = []
    if any(p in low for p in SNS_PATTERNS):
        barriers.append("sns_required")
    if kind == "체험단":
        barriers.append("blog_required")
    barrier_flags = ",".join(barriers) if barriers else "none"

    # Stage 3: Confidence scoring
    if status == "active":
        if form_type in ("google_form", "naver_form", "moaform", "walla"):
            confidence += 18
        if track == "public_rss":
            confidence += 14
            if sub_tag == "이벤트":
                sub_tag = "공공설문"
        if prize:
            confidence += 8
        if due_date:
            confidence += 5
        if "퀴즈" in combined:
            confidence += 5
            if sub_tag == "이벤트":
                sub_tag = "퀴즈"
        if "sns_required" in barriers and kind == "경품·설문":
            confidence -= 8
        confidence = max(45, min(99, confidence))

    return {
        "id": make_item_id(canonical_url),
        "canonical_url": canonical_url,
        "kind": kind,
        "sub_tag": sub_tag,
        "title": clean_display_title,
        "src": src,
        "prize": prize or ("무료 체험/제공" if kind == "체험단" else "기프티콘·경품"),
        "estimated_value": est_val,
        "due_date": due_date,
        "announce_date": announce_date,
        "hint": hint,
        "url": url or canonical_url,
        "form_type": form_type,
        "barrier_flags": barrier_flags,
        "confidence": confidence,
        "status": status,
        "reject_reason": reject_reason,
    }
