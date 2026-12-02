"""Read the selected official DeepSeek account's balance without exposing its credential."""

from http.client import HTTPException
import json
import re
from urllib import error, request

from . import network_activity, permissions, workbench as W
from .conversation_access import live_guard
from .model_catalog import model_source, request_headers
from .tools import Tool


ENDPOINT = 'https://api.deepseek.com/user/balance'
RESPONSE_LIMIT = 16384


class _NoRedirect(request.HTTPRedirectHandler):
    def redirect_request(self, req, fp, code, msg, headers, newurl):
        return None


def fetch(key):
    query = request.Request(ENDPOINT, headers=request_headers(ENDPOINT, key), method='GET')
    try:
        with network_activity.observe('account', 'api.deepseek.com', 'GET') as observed, \
                request.build_opener(_NoRedirect()).open(query, timeout=12) as response:
            observed('response', httpStatus=getattr(response, 'status', None))
            raw = response.read(RESPONSE_LIMIT + 1)
    except error.HTTPError as exc:
        exc.close()
        if exc.code in {401, 403}:
            raise W.Problem('account_access_denied', 'DeepSeek 拒绝了当前账户的余额查询，请在模型设置中核对连接。', 403) from None
        raise W.Problem('account_service_error', f'DeepSeek 余额接口返回 HTTP {exc.code}，本次没有取得余额。', 502) from None
    except (OSError, HTTPException, ValueError):
        raise W.Problem('account_unreachable', '未能连接 DeepSeek 官方余额接口，稍后可重试。', 502) from None
    if len(raw) <= RESPONSE_LIMIT:
        try:
            return json.loads(raw)
        except (UnicodeError, ValueError, RecursionError):
            pass
    raise W.Problem('account_invalid_response', 'DeepSeek 未返回可核对的余额。', 502)


def _balances(receipt):
    entries = receipt.get('balance_infos') if isinstance(receipt, dict) else None
    amounts = []
    seen = set()
    if isinstance(entries, list) and 0 < len(entries) <= 2:
        for item in entries:
            if not isinstance(item, dict):
                break
            currency, value = item.get('currency'), item.get('total_balance')
            if (currency not in ('CNY', 'USD') or currency in seen or not isinstance(value, str)
                    or len(value) > 40 or not re.fullmatch(r'-?[0-9]+(?:\.[0-9]+)?', value)):
                break
            amounts.append(dict(currency=currency, total_balance=value))
            seen.add(currency)
        else:
            return amounts
    raise W.Problem('account_invalid_response', 'DeepSeek 未返回可核对的余额和币种。', 502)


def install(registry, session, provider):
    # The desktop can bind different accounts to different runs. Never look up a global default.
    chain = getattr(provider, 'chain', None)
    selected = chain[0] if chain else provider
    service = model_source(getattr(selected, 'base_url', None)) or {}
    key = getattr(selected, 'api_key', None)
    if service.get('id') != 'deepseek' or not isinstance(key, str) or not key or not key.isascii() or not key.isprintable():
        return

    def query():
        check = live_guard(session)
        permissions.authorize(dict(kind='account-balance', provider='DeepSeek', url=ENDPOINT), validate_live=check)
        check()
        receipt = fetch(key)
        check()
        return dict(ok=True, balances=_balances(receipt))

    registry.add(Tool('get_account_balance', '用户询问余额或剩余额度时，查询本轮已配置的 DeepSeek 官方账户。'
                      '仅返回各币种的总余额。无需查找密钥文件或让用户提供密钥。',
                      dict(type='object', properties={}, additionalProperties=False), query, zone='offflow', kind='read'))
