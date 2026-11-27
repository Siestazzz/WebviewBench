"""Recognize provider quota errors, excluding normal assistant/tool content."""
import json
import re

PATTERN=re.compile(r'(?:(?:quota|credits?|balance|额度|余额|积分).{0,100}(?:exhaust|exceed|insufficient|not enough|deplet|不足|耗尽|用完|reach)|(?:exhaust|exceed|insufficient|not enough|deplet|不足|耗尽|用完).{0,100}(?:quota|credits?|balance|额度|余额|积分)|payment.required|usage.limit.reached)',re.I)
RESOURCE_LOW=re.compile(r'dedicated\s+resource\s+package\s+balance\s+is\s+low|专属资源包余额不足',re.I)
TRANSIENT=re.compile(r'rate.?limit|overloaded_error|temporarily unavailable|(?:API Error:|HTTP|status(?:\s+code)?[=:]?)\s*(?:408|429|500|502|503|504|529)\b',re.I)

def resource_balance_low(output):
    return bool(RESOURCE_LOW.search(output))

def retryable_provider_error(output):
    for line in output.splitlines():
        if resource_balance_low(line):return True
        try:obj=json.loads(line)
        except (ValueError,TypeError):
            if re.match(r'^(?:Error:|API Error:|ERROR\b|FATAL\b)',line,re.I) and TRANSIENT.search(line):return True
            continue
        if not isinstance(obj,dict):continue
        kind=str(obj.get('type','')).lower()
        if kind=='error' or obj.get('is_error') is True or (kind in ('result','system') and obj.get('error')):
            payload=json.dumps(obj,ensure_ascii=False)
            if resource_balance_low(payload) or TRANSIENT.search(payload):return True
    return False

def quota_error(output):
    for line in output.splitlines():
        # This transient provider failure has an explicitly authorized retry policy.
        if resource_balance_low(line):continue
        try: obj=json.loads(line)
        except (ValueError,TypeError):
            if re.match(r'^(?:Error:|API Error:|ERROR\b|FATAL\b)',line,re.I) and PATTERN.search(line):
                return True
            continue
        if not isinstance(obj,dict):continue
        kind=str(obj.get('type','')).lower()
        if kind=='error' or obj.get('is_error') is True or (kind in ('result','system') and obj.get('error')):
            payload=json.dumps(obj,ensure_ascii=False)
            if resource_balance_low(payload):continue
            if PATTERN.search(payload):return True
    return False

def tail(path,limit=65536):
    try:
        with path.open('rb') as stream:
            stream.seek(0,2);size=stream.tell();stream.seek(max(0,size-limit))
            return stream.read().decode(errors='replace')
    except OSError:return ''
