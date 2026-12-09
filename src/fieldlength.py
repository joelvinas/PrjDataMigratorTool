#!/usr/bin/env python3
"""Longest value of a text field and what it suggests. Standard library only; pure functions; no record value is kept (only a number).

Two suggestions, both for a person to accept or ignore (nothing is changed or removed by this module):
  * LONG_TEXT_ABOVE (255): a single-line text field whose longest value is over 255 characters should probably be a long text field.
  * REMOVE_ABOVE (10,000): a text or long text field whose longest value is over 10,000 characters will not load properly, so consider leaving it out of the import.
Both limits are PROVISIONAL (not confirmed by Adobe documentation). "Over" means strictly more: 255 and 10,000 characters themselves are fine.
"""
import namedrefs as nr

LONG_TEXT_ABOVE = 255
REMOVE_ABOVE = 10000
SHORT_TEXT_TYPES = frozenset({"singleLineText", "email", "url", "phoneNumber"})
LONG_TEXT_TYPES = frozenset({"multilineText", "richText"})
TEXT_TYPES = SHORT_TEXT_TYPES | LONG_TEXT_TYPES
COMPUTED_TYPES = frozenset({"formula", "rollup", "multipleLookupValues"})


def text_type(data_type, result_type=None):
    """The text type a field's values have, or None when it is not a text field. A formula, rollup or lookup counts by what it returns."""
    if data_type in TEXT_TYPES:
        return data_type
    if data_type in COMPUTED_TYPES and result_type in TEXT_TYPES:
        return result_type
    return None


def is_measured(data_type, result_type=None):
    return text_type(data_type, result_type) is not None


def value_length(v):
    """The length in characters of a text value, or None for anything that is not a string (a list, a number, an empty string counts as 0)."""
    return len(v) if isinstance(v, str) else None


def advise(data_type, result_type, max_length):
    """None, or {'kind': 'remove' | 'long-text', 'max_length', 'limit', 'sentence' (no field name in it: the caller adds the name)}. The worst wins."""
    t = text_type(data_type, result_type)
    if t is None or not isinstance(max_length, int) or isinstance(max_length, bool):
        return None
    if max_length > REMOVE_ABOVE:
        return {"kind": "remove", "max_length": max_length, "limit": REMOVE_ABOVE,
                "sentence": "its longest value is %s characters, over %s, so it will probably not load properly: consider leaving it out of the import (provisional limit)."
                            % ("{:,}".format(max_length), "{:,}".format(REMOVE_ABOVE))}
    if max_length > LONG_TEXT_ABOVE and t in SHORT_TEXT_TYPES:
        return {"kind": "long-text", "max_length": max_length, "limit": LONG_TEXT_ABOVE,
                "sentence": "its longest value is %s characters, over %s, so it should probably be a long text field (provisional limit)."
                            % ("{:,}".format(max_length), "{:,}".format(LONG_TEXT_ABOVE))}
    return None


def hint(field_name, field_id, data_type, result_type, max_length):
    """advise() plus a bracketed sentence naming the field, or None."""
    a = advise(data_type, result_type, max_length)
    if a:
        a = dict(a, text="%s: %s" % (nr.ref(field_name, field_id), a["sentence"]))
    return a
