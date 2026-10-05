#!/usr/bin/env python3
"""Jev 재선택 변형 비교 (2026-10-05 신설).

**왜 이제야 하나.** 10-04 에 네 가지 변형을 재 봤지만 채점기가 ±5점씩 흔들려
「좋아졌다」고 말할 수 없었다. 10-05 에 채점기를 고쳐(후보별 독립 판정 + 판정 캐시)
회차 폭이 3점으로 줄었다. **자가 먼저 단단해져야 변형 비교가 의미를 갖는다.**

재는 것: 같은 후보 묶음에 변형별 Jev 를 걸고 top5 점수를 비교한다.
판정은 faq_retrieval_rubric.py 의 캐시를 그대로 쓴다 — 변형끼리 같은 자로 잰다.

⚠ 운영 Jev 는 Vertex(gemini-2.5-flash), 이 하네스는 gpt-4o-mini 다.
  **기법의 우열을 보는 것이지 운영 점수를 예측하는 것이 아니다.**

    python3 faq_jev_variants.py            # 전체
    python3 faq_jev_variants.py --n 8      # 앞 8질의
"""
import importlib.util, json, re, statistics, sys

spec = importlib.util.spec_from_file_location(
    "rub", "/home/ubuntu/work-orchestrator/scripts/faq_retrieval_rubric.py")
R = importlib.util.module_from_spec(spec); spec.loader.exec_module(R)


def ask(q, cands, order, n):
    lst = "\n".join(f"{i+1}. {cands[idx]}" for i, idx in enumerate(order))
    t = R.chat(f"질문에 **실제로 답이 되는** 후보를 고르세요.\n\n질문: {q}\n\n후보:\n{lst}\n\n"
               "규칙\n- 말투나 문장 꼴이 비슷한 것이 아니라 **주제가 같은 것**을 고릅니다.\n"
               f"- 답이 되는 것이 {n}개보다 적으면 적게 고릅니다. 숫자를 채우지 마세요.\n"
               "- 설명 없이 **번호만 쉼표로** 적습니다. 좋은 순서대로.", 120)
    out = []
    for m in [int(x) for x in re.findall(r"\d+", t)]:
        if 1 <= m <= len(order) and order[m-1] not in out:
            out.append(order[m-1])
    return out[:n]


def jev(q, cands, n=5, two_pass=True, merge="intersect"):
    fwd = list(range(len(cands)))
    a = ask(q, cands, fwd, n)
    if not two_pass:
        rest = [i for i in fwd if i not in a]
        return [cands[i] for i in (a + rest)[:n]]
    b = ask(q, cands, fwd[::-1], n)
    score = lambda i: (i in a) + (i in b)
    def rank(i):
        rs = [x for x in (a.index(i) if i in a else None,
                          b.index(i) if i in b else None) if x is not None]
        return sum(rs) / len(rs) if rs else 99
    if merge == "intersect":          # 현행 — 두 번 다 고른 것을 앞세운다
        picked = sorted([i for i in fwd if score(i)], key=lambda i: (-score(i), rank(i)))
    elif merge == "avgrank":          # 평균 순위만 본다(교차 가산 없음)
        picked = sorted([i for i in fwd if score(i)], key=rank)
    elif merge == "forward_first":    # 정방향 순서를 유지하고 역방향은 동점자만 가린다
        picked = a + [i for i in b if i not in a]
    rest = [i for i in fwd if i not in picked]
    return [cands[i] for i in (picked + rest)[:n]]


VARIANTS = [
    ("현행 (16건·양방향·교차우선)", dict(k=16, two_pass=True,  merge="intersect")),
    ("후보 24건",                  dict(k=24, two_pass=True,  merge="intersect")),
    ("후보 32건",                  dict(k=32, two_pass=True,  merge="intersect")),
    ("후보 48건",                  dict(k=48, two_pass=True,  merge="intersect")),
    ("단방향 (한 번만 물음)",        dict(k=16, two_pass=False, merge="intersect")),
    ("병합=평균순위",               dict(k=16, two_pass=True,  merge="avgrank")),
    ("병합=정방향우선",             dict(k=16, two_pass=True,  merge="forward_first")),
]


def main():
    n = int(sys.argv[sys.argv.index("--n") + 1]) if "--n" in sys.argv else len(R.QUERIES)
    reps = int(sys.argv[sys.argv.index("--reps") + 1]) if "--reps" in sys.argv else 3
    gold = R._gold_load()
    pool = {}
    for q in R.QUERIES[:n]:
        pool[q] = R.retrieve(q, k=100, jev_in=48)      # 가장 큰 변형에 맞춰 한 번만 받는다
    res = {name: [] for name, _ in VARIANTS}
    for name, cfg in VARIANTS:
        for r in range(reps):
            tot = 0
            for q in R.QUERIES[:n]:
                c = pool[q][:cfg["k"]]
                if len(c) < 2:
                    continue
                picked = jev(q, c, 5, cfg["two_pass"], cfg["merge"])
                tot += R.score(q, picked, gold)
            res[name].append(tot)
            R._gold_save(gold)
        m = res[name]
        print(f"  {name:26s} 평균 {statistics.mean(m):5.1f}/{n*5}"
              f"  ({', '.join(map(str, m))})  폭 {max(m)-min(m)}")
    R._gold_save(gold)
    print("\n" + "=" * 62)
    base = statistics.mean(res[VARIANTS[0][0]])
    for name, _ in VARIANTS:
        m = statistics.mean(res[name])
        d = m - base
        mark = "" if name == VARIANTS[0][0] else f"  {d:+.1f}"
        print(f"  {statistics.mean(res[name])/ (n*5)*100:5.1f}%  {name}{mark}")
    print("=" * 62)
    print("※ 회차 폭보다 작은 차이는 차이가 아니다.")
    json.dump(res, open("/home/ubuntu/work-orchestrator/results/faq-jev-variants.json", "w",
                        encoding="utf-8"), ensure_ascii=False, indent=1)


if __name__ == "__main__":
    main()
