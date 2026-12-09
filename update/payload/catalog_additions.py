"""Auction IDs verified separately from EXBO's incomplete public listing.

RU j0gv7: Huge Gift, active lots and sales verified on 2026-12-09.
No prices, market observations, credentials or other regions are fabricated.
"""
from pathlib import Path


GIFT_ID = 'j0gv7'
GIFT = {
    'id': GIFT_ID, 'name': 'Огромный подарок', 'group': 'other',
    'category': 'other', 'realm': 'ru', 'status': {}, 'color': 'DEFAULT',
    'path': 'ru/items/other/j0gv7.json',
    'icon_path': 'ru/icons/other/j0gv7.png', 'stack_prices': True,
}


def is_local_item(item):
    return item.get('id') == GIFT_ID and item.get('realm') == 'ru'


def supplement(index, realm, rules):
    # Copy before classification; never mutate the original cache or its rows.
    rows = [dict(row) for row in index['items']]
    if realm == 'ru' and not any(row.get('id') == GIFT_ID for row in rows):
        rows.append(dict(GIFT, status={}))
    result = rules.classify(dict(index, items=rows))
    if realm == 'ru':
        for item in result['items']:
            if is_local_item(item):
                # Preserve a user's explicit category if it already exists.
                if GIFT_ID not in rules.members:
                    item.update(group='other', category_label='Новогодние подарки')
                item.update(catalog_listed=True, stack_prices=True)
    # Exclusions remain the responsibility of State.catalog_allowed as before.
    return result


def local_icon(item):
    if is_local_item(item):
        return Path(__file__).with_name('web').joinpath('catalog', 'j0gv7.png').read_bytes()
    return None
