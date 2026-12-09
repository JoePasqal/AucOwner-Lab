"""Classify the user's supplied cosmetic IDs without changing asset paths."""
import json
import re
from pathlib import Path


def catalog_group(group):
    if group in ('containers', 'backpack', 'backpacks'):
        return 'container'
    return group


class CatalogRules:
    def __init__(self, path=None):
        path = Path(path) if path else Path(__file__).with_name('cosmetic_items.json')
        records = json.loads(path.read_text(encoding='utf-8-sig'))['items']
        self.cosmetics = {x['id']: x for x in records}
        source = Path(__file__).with_name('catalog_categories.json')
        self.manifest = json.loads(source.read_text(encoding='utf-8'))
        self.members = {x['id']:x for x in self.manifest['items']}
        self.groups = self.manifest['groups']

    def classify(self, index):
        # Reapply on cached indexes too; no expiry wait or network refresh needed.
        items = []
        for raw in index['items']:
            item = dict(raw)
            cosmetic = self.cosmetics.get(item['id'])
            if cosmetic:
                item['original_group'] = item.get('original_group', item['group'])
                item['group'] = 'cosmetics'
                item['cosmetic_target'] = cosmetic['target']
                item['cosmetic_type'] = cosmetic['type']
                item['category_label'] = cosmetic['target'] + ' · ' + cosmetic['type']
            # Match localized detector names without touching IDs or asset paths.
            name = str(item.get('name', '')).casefold().replace('ё', 'е')
            if ('детектор' in name or 'detector' in name) and any(
                    re.search(r'(?<!\w)' + word + r'(?!\w)', name)
                    for word in ('пионер', 'эльбрус', 'pioneer', 'elbrus')):
                item['original_group'] = item.get('original_group', item['group'])
                item['group'] = 'device'
            member = self.members.get(item['id'])
            if member:
                item['original_group'] = item.get('original_group', raw.get('group'))
                item.update(group=member['group'], category_label=member['subtype'], catalog_listed=True)
            else:
                # A newly exported Pioneer is accepted by its official identity, never a fabricated ID.
                pioneer = ('детектор' in name or 'detector' in name) and ('pioneer' in name or 'пионер' in name)
                item['catalog_listed'] = bool(pioneer)
            item['group'] = catalog_group(item['group'])
            from stack_prices import supports_stacks
            item['stack_prices'] = supports_stacks(item)
            items.append(item)
        return dict(index, items=items)
