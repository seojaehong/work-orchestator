#!/usr/bin/env python3
"""nlrc_decisions.url 내부주소 백필.

왜 (2026-09-10)
  이레이버(el_) 4,088건이 오늘 nlrc_decisions 에 적재되면서 url 이 전부 NULL 로 들어왔다.
  이 테이블의 url 은 외부 원문이 아니라 **내부 정본 주소**다(기존 57,835/57,840 이 그렇다).
    url          = https://노란봉투법.com/decisions/{id}
    original_url = 외부 원문(bigcase/ilabor 등)
  하네스의 '외부 URL 잔존' 체크는 url IS NULL 을 제외하므로(admin_interpretations 가
  전량 NULL 이라 그렇게 만들었다) 이 4,088건은 아무 알림도 내지 않는다.

무엇을 하지 않는가
  original_url 은 건드리지 않는다. 이레이버 원문 주소는 elabor_documents 쪽 소관이고,
  여기에 외부 주소를 넣으면 migrate_urls_to_internal.py 와 충돌한다.

사용법
  python3 backfill_nlrc_url.py            # 드라이런(건수만)
  python3 backfill_nlrc_url.py --run
"""
import json
import os
import sys
import time
import urllib.parse
import urllib.request

ENV = '/home/ubuntu/work-orchestrator/repos/labor-law-guide/supabase/.env'
INTERNAL = 'https://노란봉투법.com/decisions/'
BATCH = 50


def load_env():
    env = {}
    for line in open(ENV, encoding='utf-8'):
        s = line.strip()
        if s and not s.startswith('#') and '=' in s:
            k, v = s.split('=', 1)
            env[k.strip()] = v.strip()
    return env


def main():
    run = '--run' in sys.argv
    env = load_env()
    url = env['SUPABASE_URL'].rstrip('/')
    key = env['SUPABASE_SERVICE_KEY']
    h = {'apikey': key, 'Authorization': f'Bearer {key}'}

    # 대상: url 이 NULL 이거나 빈 문자열인 행
    ids = []
    offset = 0
    while True:
        q = (f'{url}/rest/v1/nlrc_decisions?select=id&or=(url.is.null,url.eq.)'
             f'&order=id&limit=1000&offset={offset}')
        req = urllib.request.Request(q, headers=h)
        with urllib.request.urlopen(req, timeout=90) as r:
            rows = json.loads(r.read().decode())
        if not rows:
            break
        ids.extend(x['id'] for x in rows)
        if len(rows) < 1000:
            break
        offset += 1000

    print(f'대상 {len(ids)}건 (el_ {sum(1 for i in ids if i.startswith("el_"))}건)')
    if not run:
        print('드라이런. 실제로 쓰려면 --run')
        return

    done = fail = 0
    for i in ids:
        body = json.dumps({'url': INTERNAL + urllib.parse.quote(i, safe='')}).encode()
        req = urllib.request.Request(
            f'{url}/rest/v1/nlrc_decisions?id=eq.{urllib.parse.quote(i, safe="")}',
            data=body, method='PATCH',
            headers={**h, 'Content-Type': 'application/json', 'Prefer': 'return=minimal'})
        try:
            with urllib.request.urlopen(req, timeout=60) as r:
                r.read()
            done += 1
        except Exception as e:
            fail += 1
            print(f'  실패 {i}: {str(e)[:120]}')
            time.sleep(0.3)
        if done % 500 == 0 and done:
            print(f'  {done}/{len(ids)}...')

    # 싱크에서 확인한다. 로그의 done 카운트는 근거가 아니다.
    req = urllib.request.Request(
        f'{url}/rest/v1/nlrc_decisions?select=id&or=(url.is.null,url.eq.)&limit=1',
        headers={**h, 'Prefer': 'count=exact', 'Range': '0-0'})
    with urllib.request.urlopen(req, timeout=90) as r:
        left = r.headers.get('Content-Range', '*/?').split('/')[-1]
    print(f'완료 {done} / 실패 {fail} / 싱크 잔여 NULL·빈값 {left}')


if __name__ == '__main__':
    main()
