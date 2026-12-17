# -*- coding: utf-8 -*-
"""安全回归验收脚本（P4-L2 三道闸之一：安全基线）。

覆盖 5 组 27 项断言：未登录 403 / 方法语义 405 / CSRF 缺失 403 / 旧端点 404 / 客户端 Token 401，
另加敏感信息泄露检查（堆栈/DEBUG 页特征）。

注意（与原始验收清单的两处口径修正，见 4.16 评审记录）：
  - DRF dispatch 先权限后方法：405 断言必须带登录态 + CSRF，未登录永远先 403；
  - DELETE /ui/projects/<id>/、/ui/cases/<id>/、/ui/elements/<id>/ 是合法写方法
    （会真删数据），405 断言改用 PUT；对象统一用不存在的 id=999999，零副作用。

前置条件：后端已启动（python manage.py runserver 127.0.0.1:8000 --noreload），
测试用户存在（默认 testuser/Test@123456，E2E_USER/E2E_PASSWORD 可覆盖）。

运行：cd backend && .venv/Scripts/python.exe tests/e2e/security_check.py
"""
import os
import re
import sys

import requests

BASE = os.environ.get('E2E_API_BASE', 'http://127.0.0.1:8000')
API = f'{BASE}/api/v1'
USER = os.environ.get('E2E_USER', 'testuser')
PASSWORD = os.environ.get('E2E_PASSWORD', 'Test@123456')
GONE_ID = 999999  # 不存在的对象 id（405/403 在 get_object 之前，无副作用）

results = []


def check(no, desc, expected, actual, body=''):
    ok = actual == expected
    leak = bool(re.search(r'Traceback|You\'re seeing this error because', body))
    if leak:
        ok = False
    results.append((no, desc, expected, actual, ok, leak))
    mark = 'PASS' if ok else 'FAIL'
    leak_note = ' [敏感信息泄露!]' if leak else ''
    print(f'[{mark}] {no} {desc}  预期={expected} 实际={actual}{leak_note}')


def main():
    # ---- 会话 A：未登录（无任何 cookie） ----
    anon = requests.Session()

    # ---- 会话 B：登录态（csrf + login） ----
    auth = requests.Session()
    auth.get(f'{API}/auth/csrf/')
    csrf = auth.cookies.get('csrftoken', '')
    login_resp = auth.post(f'{API}/auth/login/',
                           json={'username': USER, 'password': PASSWORD},
                           headers={'X-CSRFToken': csrf})
    if login_resp.status_code != 200:
        print(f'登录失败: {login_resp.status_code} {login_resp.text[:200]}')
        return 2
    # 登录后 CSRF token 轮转，重新取
    csrf = auth.cookies.get('csrftoken', '')
    auth_headers = {'X-CSRFToken': csrf}

    print('===== 1.1 未登录访问（预期 403） =====')
    check('1.1.1', 'GET /auth/me/', 403, anon.get(f'{API}/auth/me/').status_code)
    check('1.1.2', 'GET /ui/projects/', 403, anon.get(f'{API}/ui/projects/').status_code)
    check('1.1.3', 'POST /ui/projects/', 403, anon.post(f'{API}/ui/projects/', json={}).status_code)
    check('1.1.4', f'GET /ui/projects/{GONE_ID}/cases/', 403,
          anon.get(f'{API}/ui/projects/{GONE_ID}/cases/').status_code)
    check('1.1.5', f'PATCH /ui/cases/{GONE_ID}/', 403,
          anon.patch(f'{API}/ui/cases/{GONE_ID}/', json={}).status_code)
    check('1.1.6', f'DELETE /ui/cases/{GONE_ID}/', 403,
          anon.delete(f'{API}/ui/cases/{GONE_ID}/').status_code)
    check('1.1.7', f'GET /ui/projects/{GONE_ID}/elements/', 403,
          anon.get(f'{API}/ui/projects/{GONE_ID}/elements/').status_code)
    check('1.1.8', f'GET /ui/projects/{GONE_ID}/reports/', 403,
          anon.get(f'{API}/ui/projects/{GONE_ID}/reports/').status_code)
    check('1.1.9', 'GET /ui/reports/1/', 403, anon.get(f'{API}/ui/reports/1/').status_code)

    print('===== 1.2 方法语义（登录态+CSRF，预期 405；PUT 替代合法 DELETE，id 不存在零副作用） =====')
    check('1.2.1', 'PUT /ui/projects/', 405,
          auth.put(f'{API}/ui/projects/', json={}, headers=auth_headers).status_code)
    check('1.2.2', f'PUT /ui/projects/{GONE_ID}/（原清单 DELETE 为合法方法，已修正）', 405,
          auth.put(f'{API}/ui/projects/{GONE_ID}/', json={}, headers=auth_headers).status_code)
    check('1.2.3', f'DELETE /ui/projects/{GONE_ID}/cases/', 405,
          auth.delete(f'{API}/ui/projects/{GONE_ID}/cases/', headers=auth_headers).status_code)
    check('1.2.4', f'PUT /ui/cases/{GONE_ID}/（原清单 DELETE 为合法方法，已修正）', 405,
          auth.put(f'{API}/ui/cases/{GONE_ID}/', json={}, headers=auth_headers).status_code)
    check('1.2.5', f'DELETE /ui/projects/{GONE_ID}/elements/', 405,
          auth.delete(f'{API}/ui/projects/{GONE_ID}/elements/', headers=auth_headers).status_code)
    check('1.2.6', f'PUT /ui/elements/{GONE_ID}/（原清单 DELETE 为合法方法，已修正）', 405,
          auth.put(f'{API}/ui/elements/{GONE_ID}/', json={}, headers=auth_headers).status_code)
    check('1.2.7', f'DELETE /ui/projects/{GONE_ID}/monitor/toggle/', 405,
          auth.delete(f'{API}/ui/projects/{GONE_ID}/monitor/toggle/', headers=auth_headers).status_code)

    print('===== 1.3 CSRF 缺失（带会话不带 CSRF 头，预期 403） =====')
    fresh = requests.Session()  # 全新会话连 cookie 都没有
    check('1.3.1', 'POST /auth/login/（无 CSRF）', 403,
          fresh.post(f'{API}/auth/login/', json={'username': 't', 'password': 't'}).status_code)
    check('1.3.2', 'POST /ui/projects/（会话无 CSRF 头）', 403,
          auth.post(f'{API}/ui/projects/', json={'name': 'x'}).status_code)
    check('1.3.3', f'PATCH /ui/cases/{GONE_ID}/（会话无 CSRF 头）', 403,
          auth.patch(f'{API}/ui/cases/{GONE_ID}/', json={}).status_code)
    check('1.3.4', f'POST /ui/cases/{GONE_ID}/script/（会话无 CSRF 头）', 403,
          auth.post(f'{API}/ui/cases/{GONE_ID}/script/').status_code)
    check('1.3.5', f'POST /ui/projects/{GONE_ID}/monitor/toggle/（会话无 CSRF 头）', 403,
          auth.post(f'{API}/ui/projects/{GONE_ID}/monitor/toggle/', json={'action': 'start'}).status_code)

    print('===== 1.4 旧端点废弃（预期 404） =====')
    r = auth.get(f'{API}/waibu_get_object/1/')
    check('1.4.1', 'GET /waibu_get_object/1/', 404, r.status_code, r.text[:500])
    r = auth.post(f'{API}/waibu_update_object/1/', json={}, headers=auth_headers)
    check('1.4.2', 'POST /waibu_update_object/1/', 404, r.status_code, r.text[:500])
    r = auth.post(f'{API}/waibu_run_case/', json={}, headers=auth_headers)
    check('1.4.3', 'POST /waibu_run_case/', 404, r.status_code, r.text[:500])

    print('===== 1.5 客户端 Token 鉴权（无 Token，预期 401） =====')
    check('1.5.1', 'GET /ui/client/elements/1/（无 Token）', 401,
          anon.get(f'{API}/ui/client/elements/1/').status_code)
    check('1.5.2', 'POST /ui/client/elements/1/self-heal/（无 Token）', 401,
          anon.post(f'{API}/ui/client/elements/1/self-heal/', json={}).status_code)
    check('1.5.3', 'POST /ui/client/runs/1/result/（无 Token）', 401,
          anon.post(f'{API}/ui/client/runs/1/result/', json={}).status_code)

    passed = sum(1 for r in results if r[4])
    leaks = [r for r in results if r[5]]
    print(f"\n===== {passed}/{len(results)} 通过；敏感信息泄露 {len(leaks)} 项 =====")
    return 0 if passed == len(results) and not leaks else 1


if __name__ == '__main__':
    sys.exit(main())
