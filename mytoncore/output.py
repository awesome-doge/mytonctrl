# pyright: strict

from __future__ import annotations

from typing import Any, Iterable, TypeVar

import json
import re

from mypylib.mypylib import parse
from mytoncore.vm_stack import parse_result_stack


def lc_result_to_list(text: str) -> list[Any]:
    buff = parse(text, "result:", "\n")
    if buff is None or "error" in buff:
        raise Exception(f'Failed to parse liteclient result: {text}')
    buff = buff.replace(')', ']')
    buff = buff.replace('(', '[')
    buff = buff.replace(']', ' ] ')
    buff = buff.replace('[', ' [ ')
    buff = buff.replace('bits:', '')
    buff = buff.replace('refs:', '')
    buff = buff.replace('.', '')
    buff = buff.replace(';', '')
    arr = buff.split()

    output = ""
    arrLen = len(arr)
    for i in range(arrLen):
        item = arr[i]
        if '{' in item or '}' in item:
            item = f"\"{item}\""
        if i + 1 < arrLen:
            nextItem = arr[i + 1]
        else:
            nextItem = None
        if item == '[':
            output += item
        elif nextItem == ']':
            output += item
        elif i + 1 == arrLen:
            output += item
        else:
            output += item + ', '

    data = json.loads(output)
    return data


_POOL_RESULT_LINE = re.compile(r"(?m)^[^\S\n]*result:[^\n]*$")


def _pool_int(value: str, name: str) -> int:
    if re.fullmatch(r"-?\d+", value) is None:
        raise ValueError(f"{name} is not a number: {value[:40]!r}")
    return int(value)


def _pool_round(value: str, name: str) -> list[int]:
    """A lending round: [borrowers dict or (), round id, active borrowers, borrowed, expected, returned, profit]."""
    items = parse_result_stack("result: " + value)
    if len(items) != 7:
        raise ValueError(f"{name} has {len(items)} entries, expected 7")
    return [_pool_int(x, name) for x in items[1:]]


def parse_pool_full_data_raw(text: str) -> dict[str, int | bool]:
    """The fields of an LSP v2 pool's ``get_pool_full_data_raw`` that the node needs, from lite-client output.

    ``lc_result_to_list`` cannot read this result (slices print as ``CS{Cell{..} bits: ..; refs: ..}``), and only
    the storage getter runs in lite-client at all: ``get_pool_full_data`` and ``calculate_loan_amount`` read the
    configuration and end with "error 7" there.
    The result line must be exactly the 34 entries of the KTON fork's layout, with numbers where numbers are
    expected; anything else raises, so a changed layout is never read as numbers.
    """
    lines = _POOL_RESULT_LINE.findall(text)
    if len(lines) != 1:
        raise ValueError(f"get_pool_full_data_raw: {len(lines)} result lines, expected 1: {text[-300:]!r}")
    stack = parse_result_stack(lines[0])
    if len(stack) != 34:
        raise ValueError(f"get_pool_full_data_raw: {len(stack)} entries, expected 34")
    prev, cur = _pool_round(stack[8], "previous round"), _pool_round(stack[9], "current round")
    for i in (4, 5, 6, 10, 11, 12, 13, 15, 19, 23, 25, 32, 33):   # the other plain numbers of the layout: they must be there
        _pool_int(stack[i], f"entry {i}")
    for i, kind in ((16, "CS{"), (22, "CS{"), (24, "CS{"), (26, "CS{"), (27, "CS{"), (28, "CS{"), (29, "C{"), (30, "C{"), (31, "C{")):
        if not stack[i].startswith(kind):   # addresses are slices, codes are cells
            raise ValueError(f"get_pool_full_data_raw: entry {i} is not a {kind}..}} value")
    if cur[0] != prev[0] + 1:
        raise ValueError(f"get_pool_full_data_raw: rounds {prev[0]} and {cur[0]} are not consecutive")
    if not 0 <= _pool_int(stack[3], "interest_rate") < 16777216 or not 0 <= _pool_int(stack[14], "disbalance_tolerance") <= 255:
        raise ValueError("get_pool_full_data_raw: interest rate or disbalance tolerance out of range")
    return {
        "state": _pool_int(stack[0], "state"), "halted": _pool_int(stack[1], "halted") != 0,
        "total_balance": _pool_int(stack[2], "total_balance"), "interest_rate": _pool_int(stack[3], "interest_rate"),
        "saved_validator_set_hash": _pool_int(stack[7], "saved_validator_set_hash"),
        "prev_round": prev[0], "prev_active": prev[1], "prev_borrowed": prev[2],
        "cur_round": cur[0], "cur_active": cur[1], "cur_borrowed": cur[2],
        "max_loan_per_validator": _pool_int(stack[11], "max_loan_per_validator"),
        "disbalance_tolerance": _pool_int(stack[14], "disbalance_tolerance"),
        "supply": _pool_int(stack[17], "supply"), "requested_for_withdrawal": _pool_int(stack[21], "requested_for_withdrawal"),
    }


def tlb_to_json(text: str) -> dict[str, Any]:
    # Replace brackets
    start = 0
    end = len(text)
    if '=' in text:
        start = text.find('=') + 1
    if text[start:].startswith(' x{'):  # param has no tlb scheme, return cell value
        end = text.rfind('}') + 1
        return {'_': text[start:end].strip()}
    if "x{" in text:
        end = text.find("x{")
    text = text[start:end]
    text = text.strip()
    text = text.replace('(', '{')
    text = text.replace(')', '}')

    # Add " to strings (step 1)
    buff = text
    buff = buff.replace('\r', ' ')
    buff = buff.replace('\n', ' ')
    buff = buff.replace('\t', ' ')
    buff = buff.replace('{', ' ')
    buff = buff.replace('}', ' ')
    buff = buff.replace(':', ' ')

    # Add " to strings (step 2)
    buff2 = ""
    item_list: list[str] = []
    for item in list(buff):
        if item == ' ':
            if len(buff2) > 0:
                item_list.append(buff2)
                buff2 = ""
            item_list.append(item)
        else:
            buff2 += item

    # Add " to strings (step 3)
    i = 0
    for item in item_list:
        l = len(item)
        if item == ' ':
            pass
        elif item.isdigit() is False:
            c = '"'
            item2 = c + item + c
            text = text[:i] + item2 + text[i + l:]
            i += 2
        i += l

    # set object type
    text = text.replace('{"', '{"_":"')

    # set comas
    while True:
        try:
            data = json.loads(text)
            break
        except json.JSONDecodeError as err:
            if "Expecting ',' delimiter" in err.msg:
                text = text[:err.pos] + ',' + text[err.pos:]
            elif "Expecting property name enclosed in double quotes" in err.msg:
                text = text[:err.pos] + '"_":' + text[err.pos:]
            else:
                raise err
    return data


def parse_int(key: str, text: str):
    m = re.search(rf"\b{re.escape(key)}:(\d+)", text)
    if m is None:
        raise ValueError(f"Key {key} not found in text: {text}")
    return int(m.group(1))


def parse_nanograms(key: str, text: str) -> float:
    m = re.search(
        rf"\b{re.escape(key)}:\(nanograms\s+amount:\(var_uint\s+len:\d+\s+value:(\d+)\)",
        text,
    )
    if m is None:
        raise ValueError(f"Key {key!r} not found in text: {text!r}")
    return int(m.group(1)) / 10**9


def get_var_from_text(text: str | None, search: str | None):
    if search is None or text is None:
        return
    if search not in text:
        return
    text = text[text.find(search) + len(search):]
    if text and text[0] in ':= ':
        text = text[1:]
    search2 = ')'
    if search2 in text:
        text = text[:text.find(search2)]
    search2 = ' '
    if search2 in text:
        text = text[:text.find(search2)]
    return text


def get_var_from_worker_output(text: str | None, search: str):
    if ':' not in search:
        search += ':'
    if text is None:
        return None
    if search not in text:
        return None
    start = text.find(search) + len(search)
    count = 0
    bcount = 0
    text_len = len(text)
    end = text_len
    for i in range(start, text_len):
        letter = text[i]
        if letter == '(':
            count += 1
            bcount += 1
        elif letter == ')':
            count -= 1
        if letter == ')' and count < 1:
            end = i + 1
            break
        elif letter == '\n' and count < 1:
            end = i
            break
    result = text[start:end]
    if count != 0 and bcount == 0:
        result = result.replace(')', '')
    return result


def get_var_from_dict(data: dict[str, Any], search: str) -> str | None:
    arr = search.split('.')
    search2 = arr.pop()
    d = data
    for search in arr:
        d = get_item_from_dict(d, search)
    text = get_key_from_dict(d, search2)
    result = get_var_from_text(text, search2)
    return result


def get_int_from_dict(data: dict[str, Any], search: str) -> int | None:
    result = get_var_from_dict(data, search)
    return int(result) if result is not None else None


X = TypeVar("X")
def _find_in_dict(data: dict[str, X] | None, search: str):
  if data is None:
      return None, None
  for key, item in data.items():
      if search in key:
          return key, item
  return None, None


def get_item_from_dict(data: dict[str, X] | None, search: str) -> X | None:
    return _find_in_dict(data, search)[1]


def get_key_from_dict(data: dict[str, X] | None, search: str) -> str | None:
    return _find_in_dict(data, search)[0]


def get_cell_body(buff: Iterable[str]):
    body = ""
    for item in buff:
        if "x{" not in item:
            continue
        buff = item[item.index("x{") + 2 : item.index("}")]
        buff = buff.replace("_", "")
        if len(buff) % 2 == 1:
            buff = "0" + buff
        body += buff
    return body
