#!/usr/bin/env python3
"""
validate_topics.py — blog-topic 후처리 dedup 검증 (외부 강제 게이트)

blog-topic LLM이 만든 topics-{date}.json + discovery-relay-{date}.json을 받아
DB의 최근 30일 발행 글과 키워드 비교 → 중복 발견 시 해당 topic을 REJECT.

LLM의 dedup_check가 누락한 글(다른 카테고리, 다른 cluster 매핑 오류)도 잡힘.

REJECT 처리:
  - discovery-relay-{date}.json: topic_assignments에서 *제거* (필자가 받지 못함)
  - topics-{date}.json: validator_results 필드에 결과 추가 (감사 기록)
  - 텔레그램으로 사용자에게 경고

사용법:
  validate_topics.py [YYYY-MM-DD]   # 날짜 생략 시 KST 오늘
  validate_topics.py --dry-run [YYYY-MM-DD]   # 변경 없이 결과만 출력
"""
import json
import os
import re
import sys
from datetime import datetime, timedelta
from pathlib import Path

import requests

SUPABASE_URL = "https://mewqgevgdgghhatqtuos.supabase.co"
SUPABASE_KEY = os.environ.get("SUPABASE_SERVICE_KEY", "")
# 🔴 2026-12-10 — 여기 레거시 service_role JWT 가 평문으로 박혀 있었다.
#   이 레포는 PUBLIC 이다. push 하면 트리에서 지워도 이력에 영구히 남는다.
#   2026-05-15 labor-law-guide 커밋 47a8eb14 에서 똑같이 당했고,
#   그래서 2026-11-23 에 레거시 키를 껐다(측정: 401 · enabled=false).
#   꺼진 키라도 평문은 지운다 — 토글 한 번이면 되살아난다.

RESULTS_DIR = Path("/home/ubuntu/work-orchestrator/results")

OVERLAP_THRESHOLD = 3  # 키워드 3개 이상 겹침 → REJECT (blog-topic.md STEP 1과 동일)
WINDOW_DAYS_DEEPDIVE = 30
WINDOW_DAYS_CASE_ALL = 365 * 5  # 판례분석은 ALL TIME — 5년으로 충분히 길게

# 서브클러스터 편차 게이트 (2026-07 재설계)
SUBCLUSTER_SATURATED_COUNT = 5      # 30일 5건+ → SATURATED (예외 없으면 REJECT)
SUBCLUSTER_COOLDOWN_COUNT = 3       # 14일 3건+ → COOLDOWN REJECT
SUBCLUSTER_COOLDOWN_DAYS = 14
AUTHOR_SUB_COOLDOWN_DAYS = 14       # 같은 필자가 같은 서브 재작성 금지 기간
CASE_ALL_TIME_PERMANENT_COUNT = 3   # 판례팀 ALL TIME 3건+ 서브 = PERMANENT_SATURATED

# 서브클러스터별 쿨다운 오버라이드 (2026-07-24 추가) — {(cluster_id, sub_id): cooldown_days}
# 배경: 전역 카운트/창 게이트는 '핵심 테마(노란봉투법 등)'와 '과잉 롱테일 테마'를
#       빈도로 구분 불가(company_change::transfer 13건 ≈ trade_secret 15·dispute_resolution 13).
#       → 특정 서브를 지정 기간 동안 '스누즈'. 최근 cooldown_days 내 1건이라도 있으면 REJECT.
#       manual_override 슬롯은 여전히 통과(긴급 시사 예외). all-time 영구밴 아님 — 기간 지나면 재개.
SUBCLUSTER_COOLDOWN_OVERRIDE: dict[tuple[str, str], int] = {
    ("company_change", "transfer"): 120,   # 영업양도·고용승계 — all-time 13건, 120일 스누즈
    # 2026-10-13 재홍님 「주제가 그렇게 많은데 기업회생이 또 나와??」
    #   blog-topic 이 「기업회생 중 사업장 임금·퇴직금 체크」를 수요일에 배정했다.
    #   에이전트는 중복검사를 했는데 **제목에서 「회생」·「파산」만 찾아** 0건·1건을 보고 통과시켰다.
    #   같은 영역을 다른 말로 이미 썼다 — 제목 기준 도산 5 · 대지급금 5 · 폐업 2 (체불 26은 별개).
    #   특히 06-12 「회사가 망하면 내 임금은 어디 있나 — 대지급금 신청 체크리스트」와 사실상 같은 글이다.
    #   단어를 바꾸면 통과하는 검사였다. 영역으로 묶어 180일 스누즈한다.
    ("wage_claim", "insolvency"): 180,
}

STOP_WORDS = {
    # 조사/어미
    '의', '를', '을', '이', '가', '에', '도', '는', '은', '와', '과', '로',
    '에서', '까지', '부터', '한', '된', '하는', '있는', '없는', '수', '것',
    '등', '및', '또는', '그', '이런', '저런', '—', '–', '-', '후', '전',
    '오늘', '내일', '어제', '지금', '바로', '왜', '어떻게', '어디', '언제',
    '하다', '되다', '있다', '없다', '아니다', '같다', '다르다',
    '대한', '대해', '관한', '관련', '경우', '때문', '하면', '하려',
    '점', '내', '외', '위', '아래', '안', '밖', '뒤', '옆',
    # 도메인 메타 단어 — overlap에서 제외해야 false positive 줄어듦
    '실무', '한계', '정리', '도입', '신청', '영향', '체크리스트', '해설',
    '가이드', '매뉴얼', '단계', '핵심', '쟁점', '판단', '기준', '범위',
    '내용', '효과', '방법', '절차', '실제', '상황', '사례',
    '회사가', '회사를', '회사의', '회사로', '회사에',  # "회사" + 조사 통째 토큰
    '근로자', '근로자가', '근로자를', '근로자의',
    '판정례', '판례', '시리즈', '편',  # 작품 형식어
    # 2026-05-11 추가 — false positive 감소 (간다/단축/대응 등 일반 verb/noun)
    '간다', '단축', '대응', '대상', '요건', '조건', '여부',
    '시작', '완료', '진행', '주의', '문제',
    '확인', '결정', '제도', '정책', '계산', '신고',
    # 2026-05-14 추가 — blog-case "비교·판정례" + blog-labor "상한액·인상·최대" false positive 대응
    # 도메인-중립 비교/수량/변화 부사
    '비교', '대비', '대조', '검토', '점검', '분석',
    '인상', '인하', '증가', '감소', '상승', '하락', '확대', '축소',
    '최대', '최소', '최저', '최고', '평균', '상한', '하한', '상한액', '하한액',
    '완전', '총정리', '핵심정리', '깔끔', '제대로', '확실',
    # 시간성 일반어 (연도는 별도 regex 처리)
    '최근', '지난', '올해', '이번', '다음', '향후', '신규', '기존',
    # 2026-05-15 추가 — blog-labor "되나·없으면·취업규칙" reject (조사/어미 패턴이 단어로 잡힘)
    '되나', '되는지', '됐나', '된다', '되어', '됨', '되는',
    '없으면', '없는', '없다', '없이', '없도록', '없었던', '없던',
    '있으면', '있는', '있다', '있을', '있도록',
    '한다', '한다면', '하나', '하면', '하지', '하기', '한가',
    '뒤집힌다', '뒤집힌', '뒤집힘', '뒤집히면',
    '어떻게', '어떤', '얼마', '몇',
    '나오나', '오는지', '가는지',
}

# 연도 패턴 (2024년, 2025년 등) — STOP_WORDS와 별개로 동적 제외
YEAR_PATTERN = re.compile(r'^\d{4}년?$')

EMOJI_PATTERN = re.compile(r'[🎯📌🔍⚖️📊🚀📚🏆💡⚠️📝🎬🎤🌟✨🔥💼🏢👥]')

# ─── 서브클러스터 + 유사어 그룹 로드 (2026-07 재설계) ─────────────────────
CLUSTERS_PATH = Path("/home/ubuntu/work-orchestrator/data/blog_clusters.json")


def _load_clusters() -> dict:
    if not CLUSTERS_PATH.exists():
        return {"synonym_groups": {}, "clusters": {}, "author_matrix": {}, "cooldown_rules": {}}
    return json.loads(CLUSTERS_PATH.read_text())


CLUSTERS_DATA = _load_clusters()
SYNONYM_GROUPS: dict[str, list[str]] = {
    k: v for k, v in CLUSTERS_DATA.get("synonym_groups", {}).items() if not k.startswith("_")
}


def _build_synonym_map() -> dict[str, str]:
    """단어 → canonical(그룹 이름) 매핑. '수습'·'시용'·'본채용' 모두 'probation_group' 반환."""
    m: dict[str, str] = {}
    for group_id, words in SYNONYM_GROUPS.items():
        for w in words:
            # 공백 제거 (compound 검색용) — "직장 내 괴롭힘" → "직장내괴롭힘"
            key = w.replace(" ", "")
            m[key] = group_id
    return m


SYNONYM_MAP = _build_synonym_map()


def _build_subcluster_index() -> dict[str, list[tuple[str, str]]]:
    """canonical_key → [(cluster_id, subcluster_id), ...] 인덱스.
    canonical_key는 단어 자체 또는 synonym_group id.
    """
    idx: dict[str, list[tuple[str, str]]] = {}
    clusters = CLUSTERS_DATA.get("clusters", {})
    for cluster_id, cluster in clusters.items():
        if not isinstance(cluster, dict):
            continue
        for sub_id, sub in (cluster.get("subclusters") or {}).items():
            entry = (cluster_id, sub_id)
            # synonym_group 참조
            grp = sub.get("synonym_group")
            if grp:
                idx.setdefault(grp, []).append(entry)
            # 개별 keywords
            for kw in (sub.get("keywords") or []):
                key = kw.replace(" ", "")
                idx.setdefault(key, []).append(entry)
    return idx


SUBCLUSTER_INDEX = _build_subcluster_index()


def _normalize_keyword(w: str) -> str:
    """단어를 canonical form으로 정규화. 공백 제거 후 SYNONYM_MAP 매치되면 group_id 반환."""
    key = w.replace(" ", "")
    return SYNONYM_MAP.get(key, key)


def extract_keywords(text: str) -> set[str]:
    if not text:
        return set()
    text = EMOJI_PATTERN.sub('', text)
    words = re.findall(r'[가-힣a-zA-Z0-9]+', text)
    raw = {
        w for w in words
        if len(w) >= 2
        and w not in STOP_WORDS
        and not YEAR_PATTERN.match(w)  # 2024년/2026년/2027 등 연도 제외
    }
    # 추가: text 원본에서도 synonym_group 매칭 (compound 단어 잡기)
    # 예: "직장 내 괴롭힘"은 tokenize 시 "직장/내/괴롭힘"으로 쪼개짐 → group 안 잡힘
    # 예: "임원을 해임" 같이 조사 붙은 형태는 tokenize 실패 → substring 매칭으로 잡기
    text_compact = re.sub(r'\s+', '', text)
    for compound in SYNONYM_MAP:
        if len(compound) >= 2 and compound in text_compact:
            raw.add(compound)
    # 정규화: synonym_group에 속한 단어는 group_id로 대체
    return {_normalize_keyword(w) for w in raw}


def map_to_subclusters(keywords: set[str]) -> set[tuple[str, str]]:
    """정규화된 키워드 set → (cluster_id, subcluster_id) set."""
    subs: set[tuple[str, str]] = set()
    for kw in keywords:
        for entry in SUBCLUSTER_INDEX.get(kw, []):
            subs.add(entry)
    return subs


def fetch_existing(window_days: int, category_filter: str | None = None) -> list[dict]:
    since = (datetime.utcnow() - timedelta(days=window_days)).isoformat()
    url = (
        f"{SUPABASE_URL}/rest/v1/blog_articles"
        f"?published_at=gte.{since}"
        f"&category=neq.뉴스브리핑"
        f"&select=slug,title,subtitle,tags,category,published_at"
        f"&order=published_at.desc"
    )
    if category_filter:
        url += f"&category=eq.{category_filter}"
    headers = {"apikey": SUPABASE_KEY, "Authorization": f"Bearer {SUPABASE_KEY}"}
    r = requests.get(url, headers=headers, timeout=30)
    r.raise_for_status()
    return r.json()


def article_keywords(art: dict) -> set[str]:
    kw = extract_keywords(art.get('title', '')) | extract_keywords(art.get('subtitle', ''))
    for tag in (art.get('tags') or []):
        kw |= extract_keywords(tag)
    return kw


def candidate_keywords(t: dict) -> set[str]:
    title = t.get('title') or t.get('title_suggestion') or ''
    subtitle = t.get('subtitle') or t.get('subtitle_suggestion') or ''
    return extract_keywords(title) | extract_keywords(subtitle)


def _agent_to_category(agent: str) -> str:
    """blog-{labor,news,case,guide,daily} → 사이트 카테고리 매핑"""
    m = {
        'blog-labor': '노동법', 'blog-news': '뉴스해설', 'blog-case': '판례분석',
        'blog-guide': '실무가이드', 'blog-daily': '뉴스브리핑',
    }
    return m.get(agent, '')


def _agent_to_author_name(agent: str) -> str:
    """blog-{...} → 실제 author 필드 값 매핑 (blog_articles.author와 비교용)"""
    return {
        'blog-labor': '위너스 에디터',
        'blog-news':  '뉴스룸',
        'blog-case':  '판례 분석팀',
        'blog-guide': '실무 가이드',
        'blog-daily': '데일리 브리핑',
    }.get(agent, '')


def article_subclusters(art: dict) -> set[tuple[str, str]]:
    """기존 글의 서브클러스터 매핑 (title + subtitle + tags 정규화 키워드로)."""
    kw = article_keywords(art)
    return map_to_subclusters(kw)


# 쿨다운 오버라이드 스캔용 장기(180일) 전카테고리 pool — 런당 1회 fetch 후 캐시
OVERRIDE_SCAN_WINDOW_DAYS = 180
_override_scan_cache: list[dict] | None = None


def _override_scan_pool() -> list[dict]:
    global _override_scan_cache
    if _override_scan_cache is None:
        _override_scan_cache = fetch_existing(OVERRIDE_SCAN_WINDOW_DAYS)
    return _override_scan_cache


def check_subcluster_saturation(
    cand_subclusters: set[tuple[str, str]],
    agent: str,
    existing_deepdive: list[dict],
    existing_case_all: list[dict],
    allow_exception: bool = False,
) -> tuple[str, dict] | None:
    """
    후보의 서브클러스터가 SATURATED / COOLDOWN 되었는지 검사.

    반환값:
        None → 통과
        ('SUB_SATURATED', {'sub': (cid,sid), 'count': N, 'window_days': 30}) → REJECT (30d 5건+)
        ('SUB_COOLDOWN',  {'sub': (cid,sid), 'count': N, 'window_days': 14}) → REJECT (14d 3건+)
        ('AUTHOR_SUB_REPEAT', {...}) → REJECT (같은 필자·같은 서브 14일 내 재작성)
        ('CASE_PERMANENT_SATURATED', {...}) → REJECT (판례팀 ALL TIME 3건+)
    """
    if not cand_subclusters:
        return None

    author_name = _agent_to_author_name(agent)
    now = datetime.utcnow()

    # ─── 서브클러스터 쿨다운 오버라이드 (스누즈) — 최우선 검사 ───
    # 지정 서브가 최근 N일 내 1건이라도 발행됐으면 REJECT (핵심/롱테일 구분 불가 문제 우회).
    override_subs = {s for s in cand_subclusters if s in SUBCLUSTER_COOLDOWN_OVERRIDE}
    if override_subs:
        # 쿨다운은 장기(최대 120일+)라 30일 deepdive 창을 넘어섬 → 전카테고리 장기 pool 필요.
        # _override_scan_pool()이 180일 전카테고리 글을 1회 fetch 후 캐시(런당 1회).
        scan_pool = _override_scan_pool()
        for s in override_subs:
            cd_days = SUBCLUSTER_COOLDOWN_OVERRIDE[s]
            recent = []
            for art in scan_pool:
                if s not in article_subclusters(art):
                    continue
                pub = art.get('published_at') or ''
                try:
                    pub_dt = datetime.fromisoformat(pub.replace('Z', '+00:00')).replace(tzinfo=None)
                except Exception:
                    continue
                if (now - pub_dt).days <= cd_days:
                    recent.append(pub[:10])
            if recent:
                return ('SUB_COOLDOWN_OVERRIDE', {
                    'sub': s, 'cooldown_days': cd_days,
                    'recent_count': len(recent), 'recent_dates': sorted(recent, reverse=True)[:5],
                })

    # 판례팀은 ALL TIME 판례 pool + 30d deepdive pool을 함께 봄
    if agent == 'blog-case':
        # ALL TIME 판례 카운트 (PERMANENT_SATURATED)
        alltime_sub_count: dict[tuple[str, str], int] = {}
        for art in existing_case_all:
            for s in article_subclusters(art):
                if s in cand_subclusters:
                    alltime_sub_count[s] = alltime_sub_count.get(s, 0) + 1
        for s, cnt in alltime_sub_count.items():
            if cnt >= CASE_ALL_TIME_PERMANENT_COUNT:
                return ('CASE_PERMANENT_SATURATED', {'sub': s, 'count': cnt})

    # 30일 서브 카운트 (SATURATED)
    sub_count_30d: dict[tuple[str, str], int] = {}
    author_sub_dates: dict[tuple[str, str], list[str]] = {}
    for art in existing_deepdive:
        pub = art.get('published_at') or ''
        try:
            pub_dt = datetime.fromisoformat(pub.replace('Z', '+00:00')).replace(tzinfo=None)
        except Exception:
            continue
        age_days = (now - pub_dt).days
        art_subs = article_subclusters(art)
        for s in art_subs:
            if s not in cand_subclusters:
                continue
            if age_days <= 30:
                sub_count_30d[s] = sub_count_30d.get(s, 0) + 1
            # 필자별 14일 재작성 체크
            if art.get('author', '') == author_name and age_days <= AUTHOR_SUB_COOLDOWN_DAYS:
                author_sub_dates.setdefault(s, []).append(pub[:10])

    # AUTHOR_SUB_REPEAT 우선 검사 — 같은 필자·같은 서브 14일 이내
    for s, dates in author_sub_dates.items():
        return ('AUTHOR_SUB_REPEAT', {'sub': s, 'author': author_name, 'recent_dates': sorted(dates)})

    # SUB_SATURATED (30d 5건+) — allow_exception이면 통과
    saturated = {s: c for s, c in sub_count_30d.items() if c >= SUBCLUSTER_SATURATED_COUNT}
    if saturated and not allow_exception:
        s = max(saturated, key=lambda k: saturated[k])
        return ('SUB_SATURATED', {'sub': s, 'count': saturated[s], 'window_days': 30})

    # SUB_COOLDOWN (14d 3건+) — allow_exception이면 통과
    # 14일 재계산
    sub_count_14d: dict[tuple[str, str], int] = {}
    for art in existing_deepdive:
        pub = art.get('published_at') or ''
        try:
            pub_dt = datetime.fromisoformat(pub.replace('Z', '+00:00')).replace(tzinfo=None)
        except Exception:
            continue
        if (now - pub_dt).days > SUBCLUSTER_COOLDOWN_DAYS:
            continue
        for s in article_subclusters(art):
            if s in cand_subclusters:
                sub_count_14d[s] = sub_count_14d.get(s, 0) + 1
    cooldown = {s: c for s, c in sub_count_14d.items() if c >= SUBCLUSTER_COOLDOWN_COUNT}
    if cooldown and not allow_exception:
        s = max(cooldown, key=lambda k: cooldown[k])
        return ('SUB_COOLDOWN', {'sub': s, 'count': cooldown[s], 'window_days': 14})

    return None


def find_dup(cand_kw: set[str], existing: list[dict], skip_slug: str | None = None,
             cand_category: str = '') -> tuple[dict, set[str]] | None:
    """Return (existing_article, overlap_keywords) for first match meeting threshold.
    skip_slug: ignore article whose slug equals this.
    cand_category: 후보 카테고리. 다른 카테고리면 threshold ↑ (case vs labor 다른 앵글 인식)."""
    if not cand_kw:
        return None
    best = None
    best_overlap: set[str] = set()
    for art in existing:
        if skip_slug and art.get('slug') == skip_slug:
            continue
        ex_kw = article_keywords(art)
        overlap = cand_kw & ex_kw
        # cross-category 시 threshold ↑ (3→4): case/guide/news가 labor와 dup 잡힐 때 관대
        same_category = bool(cand_category) and art.get('category', '') == cand_category
        threshold = OVERLAP_THRESHOLD if same_category else OVERLAP_THRESHOLD + 1
        if len(overlap) >= threshold and len(overlap) > len(best_overlap):
            best = art
            best_overlap = overlap
    if best is None:
        return None
    return best, best_overlap


def validate(date_str: str, dry_run: bool = False) -> dict:
    relay_path = RESULTS_DIR / f"discovery-relay-{date_str}.json"
    topics_path = RESULTS_DIR / f"topics-{date_str}.json"

    if not relay_path.exists():
        raise SystemExit(f"❌ discovery-relay 파일 없음: {relay_path}")

    relay = json.loads(relay_path.read_text())
    assignments = relay.get('topic_assignments', [])
    if not assignments:
        print(f"[validate_topics] {date_str} topic_assignments 비어있음 — skip")
        return {"accepted": [], "rejected": [], "total": 0}

    deepdive_existing = fetch_existing(WINDOW_DAYS_DEEPDIVE)
    case_all_existing = fetch_existing(WINDOW_DAYS_CASE_ALL, category_filter='판례분석')

    accepted: list[dict] = []
    rejected: list[dict] = []
    exception_log: list[dict] = []  # SATURATED 예외 발동 로그 (editor_notes.exceptions[]로 흘러감)

    for t in assignments:
        agent = t.get('agent', '?')
        slug_prefix = t.get('slug_prefix', '?')
        title = t.get('title') or t.get('title_suggestion') or ''
        cand_kw = candidate_keywords(t)

        if agent == 'blog-daily':
            accepted.append(t)
            continue

        # Manual override 슬롯은 dup-check 면제 — 사용자 명시 의도 우선
        # (참고용으로 가장 가까운 기존 글 정보는 함께 기록)
        if t.get('manual_override'):
            existing_pool_check = case_all_existing if agent == 'blog-case' else deepdive_existing
            if agent == 'blog-case':
                existing_pool_check = list({a['slug']: a for a in (deepdive_existing + case_all_existing)}.values())
            match = find_dup(cand_kw, existing_pool_check, skip_slug=slug_prefix,
                              cand_category=_agent_to_category(agent))
            if match:
                existing_art, overlap = match
                t['manual_override_dup_note'] = {
                    'closest_slug': existing_art['slug'],
                    'closest_title': existing_art.get('title', '')[:80],
                    'overlap_keywords': sorted(overlap),
                    'comment': 'lexical dup 감지됐으나 manual_override 우선 적용',
                }
                print(f"⚡ MANUAL [{agent}] {title[:60]} — dup 감지(overlap={len(overlap)}) but skip per manual_override")
            else:
                print(f"⚡ MANUAL [{agent}] {title[:60]} — dup 없음, manual_override 통과")
            accepted.append(t)
            continue

        existing_pool = case_all_existing if agent == 'blog-case' else deepdive_existing
        # blog-case도 deepdive 30일 글과 비교 (cross-category dup 차단)
        if agent == 'blog-case':
            existing_pool = list({a['slug']: a for a in (deepdive_existing + case_all_existing)}.values())

        # ─── 서브클러스터 편차 게이트 (2026-07 재설계) ───
        cand_subs = map_to_subclusters(cand_kw)
        # 예외 허용은 뉴스룸이 명시적 exception=True 플래그를 붙였을 때만
        allow_ex = (agent == 'blog-news') and bool(t.get('saturation_exception'))

        # 예외 사용 시 어떤 서브가 원래 SATURATED였는지 확인 (미허용 상태로 먼저 판정)
        would_reject_verdict = check_subcluster_saturation(
            cand_subs, agent, deepdive_existing, case_all_existing,
            allow_exception=False,
        )
        if allow_ex and would_reject_verdict is not None:
            code, info = would_reject_verdict
            if code == 'SUB_SATURATED':
                # 예외 발동 로그 기록
                exception_log.append({
                    'date': date_str,
                    'agent': agent,
                    'slug_prefix': slug_prefix,
                    'title': title[:120],
                    'subcluster': f"{info['sub'][0]}::{info['sub'][1]}",
                    'saturated_count': info['count'],
                    'reason': t.get('exception_reason', '뉴스룸 시사성 예외 (사유 미명시)'),
                })
                print(f"⚡ EXCEPTION [{agent}] {slug_prefix} — {info['sub'][0]}::{info['sub'][1]} SATURATED({info['count']}) 예외 발동")

        sub_verdict = check_subcluster_saturation(
            cand_subs, agent, deepdive_existing, case_all_existing,
            allow_exception=allow_ex,
        )
        if sub_verdict is not None:
            verdict_code, verdict_info = sub_verdict
            rejected.append({
                **t,
                'validator_status': 'REJECTED',
                'validator_reason': f"서브클러스터 {verdict_code}: {verdict_info}",
                'validator_subcluster_verdict': {
                    'code': verdict_code,
                    'info': verdict_info,
                    'cand_subclusters': sorted(f"{c}::{s}" for c, s in cand_subs),
                },
            })
            sub_name = f"{verdict_info['sub'][0]}::{verdict_info['sub'][1]}"
            print(
                f"⛔ REJECT [{agent}] {slug_prefix} — {verdict_code}\n"
                f"   후보: {title[:70]}\n"
                f"   서브: {sub_name} · info={verdict_info}"
            )
            continue

        match = find_dup(cand_kw, existing_pool, skip_slug=slug_prefix,
                          cand_category=_agent_to_category(agent))
        if match:
            existing_art, overlap = match
            rejected.append({
                **t,
                'validator_status': 'REJECTED',
                'validator_reason': f"키워드 {len(overlap)}개 겹침 (threshold {OVERLAP_THRESHOLD})",
                'validator_closest': {
                    'slug': existing_art['slug'],
                    'title': existing_art.get('title', '')[:80],
                    'category': existing_art.get('category', ''),
                    'published_at': existing_art.get('published_at', ''),
                    'overlap_keywords': sorted(overlap),
                },
            })
            print(
                f"⛔ REJECT [{agent}] {slug_prefix}\n"
                f"   후보: {title[:70]}\n"
                f"   기존: {existing_art['slug']} ({existing_art.get('category')}) {existing_art.get('title','')[:70]}\n"
                f"   겹침: {sorted(overlap)}"
            )
        else:
            accepted.append(t)
            print(f"✓ ACCEPT [{agent}] {slug_prefix}: {title[:70]}")

    summary = {
        "date": date_str,
        "validated_at": datetime.utcnow().isoformat() + "Z",
        "total": len(assignments),
        "accepted_count": len(accepted),
        "rejected_count": len(rejected),
        "rejected_details": rejected,
        "exception_log": exception_log,
    }

    # 예외 발동 이력을 topics.json의 editor_notes.exceptions에도 누적
    if not dry_run and (rejected or exception_log):
        # discovery-relay에서 REJECT된 topic 제거 — 필자가 못 받음
        if rejected:
            relay['topic_assignments'] = accepted
        relay['validator'] = summary
        relay_path.write_text(json.dumps(relay, ensure_ascii=False, indent=2))
        if rejected:
            print(f"\n💾 discovery-relay-{date_str}.json 갱신 — {len(rejected)}건 제거, {len(accepted)}건 유지")

        # topics-{date}.json에도 감사 기록 추가 + editor_notes.exceptions[] 누적
        if topics_path.exists():
            topics_data = json.loads(topics_path.read_text())
            topics_data['validator_results'] = summary
            # editor_notes.exceptions[]에 예외 로그 병합
            if exception_log:
                editor_notes = topics_data.setdefault('editor_notes', {})
                existing_ex = editor_notes.get('exceptions', [])
                if not isinstance(existing_ex, list):
                    existing_ex = []
                editor_notes['exceptions'] = existing_ex + exception_log
                print(f"⚡ editor_notes.exceptions[]에 {len(exception_log)}건 예외 기록 추가")
            topics_path.write_text(json.dumps(topics_data, ensure_ascii=False, indent=2))

    return summary


def notify_telegram(summary: dict) -> None:
    if summary['rejected_count'] == 0:
        return
    lines = [
        f"⚠️ topic-validator {summary['date']}: {summary['rejected_count']}건 REJECT",
        f"  (총 {summary['total']}건 중 {summary['accepted_count']}건 통과)",
        "",
    ]
    for r in summary['rejected_details']:
        agent = r.get('agent', '?')
        slug = r.get('slug_prefix', '?')
        closest = r.get('validator_closest', {})
        kws = ','.join(closest.get('overlap_keywords', [])[:5])
        lines.append(
            f"⛔ [{agent}] {slug}\n"
            f"  후보: {(r.get('title') or r.get('title_suggestion') or '')[:60]}\n"
            f"  기존: {closest.get('slug')} ({closest.get('category')})\n"
            f"  겹침: {kws}"
        )
    msg = "\n".join(lines)
    try:
        os.system(f"/home/ubuntu/notify-telegram.sh {json.dumps(msg, ensure_ascii=False)} > /dev/null 2>&1")
    except Exception:
        pass


def main():
    args = [a for a in sys.argv[1:] if not a.startswith('--')]
    dry_run = '--dry-run' in sys.argv
    if args:
        date_str = args[0]
    else:
        kst_now = datetime.utcnow() + timedelta(hours=9)
        date_str = kst_now.strftime('%Y-%m-%d')

    print(f"[validate_topics] date={date_str} dry_run={dry_run}")
    summary = validate(date_str, dry_run=dry_run)

    print(f"\n=== Summary ===")
    print(f"Total assignments: {summary['total']}")
    print(f"  ✓ accepted: {summary['accepted_count']}")
    print(f"  ⛔ rejected: {summary['rejected_count']}")

    if not dry_run:
        notify_telegram(summary)

    sys.exit(0 if summary['rejected_count'] == 0 else 2)


if __name__ == '__main__':
    main()
