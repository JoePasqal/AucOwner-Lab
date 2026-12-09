"""Quantity quotes are arithmetic examples, never claims of available lots."""
NON_STACK = {'weapon','armor','attachment','weapon_modules','melee','container','containers','backpack','backpacks','device','cosmetics','premium','battlepass'}


def supports_stacks(item, observed_amount=1):
    if item.get('group') in NON_STACK:
        return False
    name = str(item.get('name','')).casefold().replace('ё','е')
    known = any(x in name for x in ('инструмент','запчаст','блок данных','лимбоплазм','медной проволок','вещество','tools','spare parts'))
    return bool(item.get('stack_prices') or known or item.get('group') in ('parts','paint','ammo','bullet','medicine','food','drink','supply','consumable') or observed_amount>1)
