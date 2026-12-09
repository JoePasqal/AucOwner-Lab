"""Explicit user exclusions. Acquisition method is not a universal trade flag."""
import json
import re
import unicodedata
from pathlib import Path


def normalize_name(name):
    text = unicodedata.normalize('NFKC', str(name)).casefold().replace('ё', 'е')
    return ''.join(c for c in text if c.isalnum())


class Exclusions:
    def __init__(self, path=None):
        path = Path(path) if path else Path(__file__).with_name('excluded_items.json')
        self.records = json.loads(path.read_text(encoding='utf-8-sig'))['items']
        self.by_name = {normalize_name(name): x for x in self.records if x.get('match') != 'id'
                        for name in [x['name'], *x.get('aliases', [])]}
        self.by_id = {item_id: x for x in self.records for item_id in x.get('ids', [])}
        hidden = Path(__file__).with_name('user_hidden_items.json')
        self.hidden = {x['id']:x for x in json.loads(hidden.read_text(encoding='utf-8'))['items']}

    def user_hidden(self, item):
        return str(item.get('id','')) in self.hidden

    def reason(self, item):
        if self.user_hidden(item):
            return 'user_hidden'
        # Cyrillic А and visually identical Latin A are both excluded, suffix only.
        if re.search(r'\(\s*[АA]\s*\)\s*$', unicodedata.normalize('NFKC', str(item.get('name', ''))), re.I):
            return 'suffix_a'
        record = self.by_id.get(item.get('id')) or self.by_name.get(normalize_name(item.get('name', '')))
        if record and item.get('catalog_listed') and record['reason'] in ('barter','barter_attachment'):
            return None  # The user's latest explicit ID list overrides the older barter list.
        return record['reason'] if record else None

    def blocked(self, item):
        return self.reason(item) is not None

    def describe(self, items):
        blocked = [x for x in items if self.blocked(x)]
        return {'rules': len(self.records)+len(self.hidden), 'hidden': len(blocked),
                'user_hidden':sum(self.user_hidden(x) for x in items),
                'barter': sum(self.reason(x) in ('barter', 'barter_attachment') for x in blocked),
                'barter_attachments': sum(self.reason(x) == 'barter_attachment' for x in blocked),
                'session_reward': sum(self.reason(x) == 'session_reward' for x in blocked)}
