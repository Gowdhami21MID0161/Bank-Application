"""Function (tool) calling for the transaction-explanation use case.

The model never sees transaction data up front. It must *ask* for it by calling
get_recent_transactions(account_id). This service then:
  1. validates ownership by asking account-service with the CALLER's identity
     (another customer's account -> 403 -> the tool returns ACCESS_DENIED),
  2. executes the call against transaction-service with the caller's identity,
  3. minimises the data (counterparty account numbers masked) before handing it to the model.
The tool definitions live in the versioned prompt template (prompts/transaction_explain/v1.yaml).
"""
import json
import logging
import time
from dataclasses import dataclass, field

from bankcommon.errors import APIError
from bankcommon.http import ServiceClient
from bankcommon.security import Identity

from . import prompts
from .config import GenParams, settings
from .llm import Usage, chat

log = logging.getLogger("ai.tools")

accounts = ServiceClient("account-service", settings.account_service_url)
transactions = ServiceClient("transaction-service", settings.transaction_service_url)
MAX_TOOL_ROUNDS = 4


def _mask(acct: str | None) -> str | None:
    return f"XXXXXXXX{acct[-4:]}" if acct else None


@dataclass
class ToolTrace:
    calls: list[dict] = field(default_factory=list)
    own_accounts: set[str] = field(default_factory=set)
    denied: bool = False


def list_my_accounts(ident: Identity, trace: ToolTrace) -> dict:
    rows = accounts.get("/accounts", headers=ident.headers()).json()
    trace.own_accounts.update(r["account_number"] for r in rows)
    return {"accounts": [{"account_id": r["account_number"], "type": r["account_type"], "balance": r["balance"],
                          "currency": r["currency"], "nickname": r.get("nickname")} for r in rows]}


def get_recent_transactions(ident: Identity, trace: ToolTrace, account_id: str, limit: int = 5) -> dict:
    limit = max(1, min(int(limit or 5), 20))
    try:
        acc = accounts.get(f"/accounts/{account_id}", headers=ident.headers()).json()  # ownership check
    except APIError as exc:
        if exc.status_code in (403, 404):
            trace.denied = True
            log.warning("tool_access_denied", extra={"tool": "get_recent_transactions", "status": exc.status_code})
            return {"error": "ACCESS_DENIED",
                    "message": "This account does not exist or does not belong to the signed-in customer."}
        raise
    if acc["user_id"] != ident.user_id:  # defence in depth: admins must not use the assistant on others' data
        trace.denied = True
        return {"error": "ACCESS_DENIED", "message": "The assistant only reads the signed-in customer's own accounts."}
    trace.own_accounts.add(acc["account_number"])
    stmt = transactions.get("/transactions/recent", params={"account_id": acc["id"], "limit": limit},
                            headers=ident.headers()).json()
    return {"account_id": acc["account_number"], "account_type": acc["account_type"],
            "current_balance": stmt["current_balance"], "currency": "INR", "order": "newest_first",
            "transactions": [{"date": t["date"][:16].replace("T", " "), "type": t["type"], "amount": t["amount"],
                              "signed_amount": t["signed_amount"], "balance_after": t["running_balance"],
                              "description": t["description"], "counterparty": _mask(t["counterparty_account"])}
                             for t in stmt["transactions"]]}


TOOL_IMPLS = {"list_my_accounts": list_my_accounts, "get_recent_transactions": get_recent_transactions}


def explain_transactions(question: str, ident: Identity, usage: Usage, account_hint: str | None = None,
                         params: GenParams | None = None) -> tuple[str, ToolTrace, prompts.PromptTemplate]:
    params = params or settings.txn_params
    tpl = prompts.load("transaction_explain", settings.txn_prompt_version)
    hint = f"The customer selected account {account_hint}." if account_hint else "No account was pre-selected."
    messages = tpl.render(question=question, account_hint=hint, today=time.strftime("%Y-%m-%d"))
    trace = ToolTrace()
    for _ in range(MAX_TOOL_ROUNDS):
        res = chat(messages, temperature=params.temperature, top_p=params.top_p, max_tokens=params.max_tokens,
                   usage=usage, tools=tpl.tools, purpose=f"transaction_explain:{tpl.version}")
        if not res.tool_calls:
            return (res.content or "").strip(), trace, tpl
        messages.append({"role": "assistant", "content": res.content,
                         "tool_calls": [{"id": tc.id, "type": "function",
                                         "function": {"name": tc.function.name, "arguments": tc.function.arguments}}
                                        for tc in res.tool_calls]})
        for tc in res.tool_calls:
            name = tc.function.name
            try:
                args = json.loads(tc.function.arguments or "{}")
            except ValueError:
                args = {}
            impl = TOOL_IMPLS.get(name)
            started = time.perf_counter()
            if impl is None:
                result, status = {"error": "UNKNOWN_TOOL"}, "rejected"
            else:
                try:
                    result = impl(ident, trace, **{k: v for k, v in args.items() if k in ("account_id", "limit")})
                    status = "denied" if result.get("error") == "ACCESS_DENIED" else "ok"
                except APIError as exc:
                    result, status = {"error": exc.code, "message": exc.message}, "error"
                except TypeError:
                    result, status = {"error": "BAD_ARGUMENTS"}, "rejected"
            trace.calls.append({"tool": name, "arguments": args, "status": status,
                                "rows_returned": len(result.get("transactions", result.get("accounts", []))),
                                "duration_ms": round((time.perf_counter() - started) * 1000, 1)})
            log.info("tool_call", extra={"tool": name, "arguments": args, "status": status})
            messages.append({"role": "tool", "tool_call_id": tc.id, "content": json.dumps(result)})
    return ("I couldn't complete the explanation of your transactions. Please try again or view your statement.",
            trace, tpl)
