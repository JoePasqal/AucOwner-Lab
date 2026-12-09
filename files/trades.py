"""Local manual purchase/sale journal. No API trading or inferred sales."""
from copy import deepcopy
from datetime import date, timedelta
from decimal import Decimal, InvalidOperation, ROUND_HALF_UP
import json
import os
import shutil
from pathlib import Path
import uuid
from market import LabError, atomic_json, stamp, parse_time
from market_locks import file_lock

TRADE_REGIONS = ('RU', 'EU', 'NA', 'SEA')

def decimal_field(value, name, minimum, maximum):
    if isinstance(value, bool): raise LabError('Некорректное поле: ' + name)
    try:
        result = Decimal(str(value))
        if not result.is_finite() or not Decimal(str(minimum)) <= result <= Decimal(str(maximum)):
            raise InvalidOperation()
        return result
    except (InvalidOperation, ValueError, TypeError):
        raise LabError('Некорректное поле: ' + name) from None


def parameters(payload):
    quantity = decimal_field(payload.get('quantity', 1), 'количество', 1, 1000000000)
    if quantity != quantity.to_integral_value(): raise LabError('Количество должно быть целым.')
    result = {'quantity': int(quantity)}
    for name in ('buy_price', 'planned_price'):
        result[name] = str(decimal_field(payload.get(name), name, 0, 10**15).quantize(Decimal('.01')))
    result['fee'] = str(decimal_field(payload.get('fee', 5), 'комиссия', 0, 50).quantize(Decimal('.01')))
    return result


def balance_amount(value):
    balance = decimal_field(value, 'текущий баланс', 0, 10**15)
    if balance != balance.to_integral_value():
        raise LabError('Введите баланс целым числом.')
    return int(balance)


def totals(position, actual=False):
    quantity = Decimal(position['quantity'])
    buy = Decimal(position['buy_price'])*quantity
    sell = Decimal(position['sold_price'] if actual else position['planned_price'])*quantity
    fee = sell*Decimal(position['fee'])/100
    def money(value): return float(value.quantize(Decimal('.01'), rounding=ROUND_HALF_UP))
    profit = sell-fee-buy
    return {'spent': money(buy), 'gross_sale': money(sell), 'commission': money(fee),
            'net_sale': money(sell-fee), 'profit': money(profit),
            'roi_pct': float(profit/buy*100) if buy else None}


class TradeBook:
    def __init__(self, root):
        self.path = Path(root)/'data'/'purchases-sales.json'
        self.lock = file_lock(self.path)
        self.positions = {}
        self.balances = {}
        self.error = None
        self._last_signature = None
        with self.lock:
            self._sync()

    def _signature(self):
        try:
            info = self.path.stat()
        except FileNotFoundError:
            return None
        return info.st_mtime_ns, info.st_size

    def _sync(self):
        try:
            signature = self._signature()
            if signature is None:
                self._last_signature = None
                self.error = None
                return
            if signature == self._last_signature and not self.error:
                return
            for _ in range(3):
                positions, balances = self._parse(json.loads(self.path.read_text(encoding='utf-8')))
                current = self._signature()
                if current == signature:
                    self.positions, self.balances = positions, balances
                    self._last_signature = signature
                    self.error = None
                    return
                signature = current
            raise OSError('Журнал меняется во время чтения.')
        except (OSError, ValueError, KeyError, TypeError, AttributeError, LabError):
            self.error = 'Не удалось прочитать журнал сделок. Сохранённый файл не перезаписывается. Проверьте резервную копию purchases-sales.json.bak.'

    @staticmethod
    def _parse(data):
        if not isinstance(data, dict) or data.get('schema') != 1 or not isinstance(data.get('positions'), dict):
            raise ValueError('Некорректная структура журнала.')
        positions = deepcopy(data['positions'])
        for key, row in positions.items():
            if not isinstance(row, dict) or row['id'] != key or row['status'] not in ('open', 'sold') or not isinstance(row['item'], dict):
                raise ValueError('Некорректная позиция.')
            row.update(parameters(row))
            if not parse_time(row.get('bought_at')) or not parse_time(row.get('updated')):
                raise ValueError('Некорректная дата.')
            if not isinstance(row['item'].get('id'), str) or not isinstance(row['item'].get('name'), str):
                raise ValueError('Некорректный предмет.')
            if row['status'] == 'sold':
                row['sold_price'] = str(decimal_field(row['sold_price'], 'цена продажи', 0, 10**15).quantize(Decimal('.01')))
                if not parse_time(row.get('sold_at')):
                    raise ValueError('Некорректная дата продажи.')
                if 'sold_day' in row:
                    if not isinstance(row['sold_day'], str) or date.fromisoformat(row['sold_day']).isoformat() != row['sold_day']:
                        raise ValueError('Некорректный день продажи.')
                    offset = decimal_field(row.get('sold_utc_offset_minutes'), 'часовой пояс продажи', -840, 840)
                    if offset != offset.to_integral_value():
                        raise ValueError('Некорректный часовой пояс.')
        balances = data.get('balances', {})
        if not isinstance(balances, dict) or any(region not in TRADE_REGIONS for region in balances):
            raise ValueError('Некорректные регионы баланса.')
        return positions, {region: balance_amount(value) for region, value in balances.items()}

    def _commit(self, positions, *, balances=None):
        if self.error: raise LabError(self.error)
        if self._signature() != self._last_signature:
            self._sync()
            raise LabError(self.error or 'Журнал изменён другой копией. Повторите действие.')
        balances = self.balances if balances is None else balances
        try:
            if self.path.exists():
                backup = self.path.with_name(self.path.name + '.bak')
                temporary = backup.with_name(backup.name + '.tmp')
                try:
                    shutil.copyfile(self.path, temporary)
                    # Windows FlushFileBuffers/_commit requires write access.
                    with temporary.open('r+b') as handle:
                        handle.flush()
                        os.fsync(handle.fileno())
                    temporary.replace(backup)
                finally:
                    temporary.unlink(missing_ok=True)
            atomic_json(self.path, {'schema':1,'positions':positions,'balances':balances})
        except OSError:
            raise LabError('Не удалось сохранить журнал на диск. Предыдущие записи не изменены.') from None
        self.positions = positions
        self.balances = balances
        self._last_signature = self._signature()

    def set_balance(self, region, value):
        if region not in TRADE_REGIONS:
            raise LabError('Некорректный регион.')
        balance = None if value is None else balance_amount(value)
        with self.lock:
            self._sync()
            balances = self.balances.copy()
            if balance is None:
                balances.pop(region, None)
            else:
                balances[region] = balance
            self._commit(self.positions, balances=balances)

    def _open(self, key):
        self._sync()
        if self.error: raise LabError(self.error)
        row = self.positions.get(key)
        if not row: raise LabError('Позиция не найдена.')
        if row['status'] != 'open': raise LabError('Эта позиция уже продана и находится в истории.')
        return row

    def create(self, item, region, payload):
        if region not in TRADE_REGIONS:
            raise LabError('Некорректный регион.')
        params = parameters(payload)
        with self.lock:
            self._sync()
            if self.error: raise LabError(self.error)
            key = uuid.uuid4().hex
            row = dict(params, id=key, region=region, status='open', bought_at=stamp(), updated=stamp(),
                       item={k:deepcopy(item[k]) for k in ('id','name','group','category','path','realm','color') if k in item})
            rows = deepcopy(self.positions); rows[key] = row
            self._commit(rows)
            return key

    def update(self, key, payload):
        params = parameters(payload)
        with self.lock:
            self._open(key)
            rows = deepcopy(self.positions)
            rows[key].update(params, updated=stamp())
            self._commit(rows)

    def clone(self, key):
        with self.lock:
            row = deepcopy(self._open(key))
            return self.create(row['item'], row['region'], row)

    def remove(self, key, confirmed=False):
        if confirmed is not True: raise LabError('Нужно подтвердить удаление покупки.')
        with self.lock:
            self._open(key)
            rows=deepcopy(self.positions)
            del rows[key]
            self._commit(rows)

    def sell(self, key, payload):
        # Commit edited purchase parameters and the actual sale in one disk write.
        params = parameters(payload)
        sold = decimal_field(payload.get('sold_price'), 'фактическая цена продажи', 0, 10**15)
        with self.lock:
            original = self._open(key)
            if params['quantity'] > original['quantity']:
                raise LabError('Количество продажи больше остатка в покупке.')
            remaining = original['quantity'] - params['quantity']
            rows = deepcopy(self.positions)
            sold_at=stamp()
            moment=parse_time(sold_at)
            # Record the user's calendar date once; later timezone changes must not move a sale.
            local_offset=int(moment.astimezone().utcoffset().total_seconds()/60)
            offset=decimal_field(payload.get('utc_offset_minutes',local_offset), 'часовой пояс продажи', -840, 840)
            if offset!=offset.to_integral_value():raise LabError('Некорректный часовой пояс продажи.')
            sold_day=(moment+timedelta(minutes=int(offset))).date().isoformat()
            rows[key].update(params, status='sold', sold_at=sold_at, sold_day=sold_day,
                             sold_utc_offset_minutes=int(offset),updated=stamp(),sold_price=str(sold.quantize(Decimal('.01'))))
            if remaining:
                remainder = deepcopy(original)
                remainder.update(id=uuid.uuid4().hex, quantity=remaining, updated=sold_at)
                rows[remainder['id']] = remainder
            self._commit(rows)
            return remaining

    def view(self):
        with self.lock:
            self._sync()
            opened, history = [], []
            for raw in self.positions.values():
                row = deepcopy(raw)
                row['totals'] = totals(row, actual=row['status']=='sold')
                (history if row['status']=='sold' else opened).append(row)
            opened.sort(key=lambda x:x['bought_at'], reverse=True)
            history.sort(key=lambda x:x['sold_at'], reverse=True)
            # Sum position totals through Decimal to avoid floating accumulation.
            def total(rows, key): return sum((Decimal(str(r['totals'][key])) for r in rows), Decimal(0))
            capital = {}
            for region in TRADE_REGIONS:
                rows = [row for row in opened if row['region'] == region]
                balance = self.balances.get(region)
                invested = total(rows, 'spent')
                proceeds = total(rows, 'net_sale')
                capital[region] = {
                    'balance': balance, 'invested': float(invested), 'proceeds': float(proceeds),
                    'at_cost': None if balance is None else float(balance + invested),
                    'potential': None if balance is None else float(balance + proceeds),
                }
            return {'open':opened, 'history':history, 'error':self.error, 'capital':capital,
                    'summary':{'invested':float(total(opened,'spent')), 'planned_profit':float(total(opened,'profit')),
                               'realized_profit':float(total(history,'profit')), 'sold_count':len(history), 'open_count':len(opened)}}
