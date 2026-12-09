"""Install the verified RU gift without replacing catalogs or user data."""
import argparse
from contextlib import contextmanager
import hashlib
import json
import os
from pathlib import Path
import tempfile


class UpdateError(Exception):
    pass


FILES = ('app.py', 'market.py', 'catalog_additions.py', 'web/catalog/j0gv7.png',
         'tests/test_gift_0437.py', 'tests/test_cosmetics_attachments.py')


def sha(data):
    return hashlib.sha256(data).hexdigest()


@contextmanager
def instance_lock(root):
    folder = root/'temp'
    folder.mkdir(exist_ok=True)
    with (folder/'app.lock').open('a+b') as handle:
        if os.name == 'nt':
            import msvcrt
            handle.seek(0, 2)
            if handle.tell() == 0:
                handle.write(b'0')
                handle.flush()
            handle.seek(0)
            try:
                msvcrt.locking(handle.fileno(), msvcrt.LK_NBLCK, 1)
            except OSError:
                raise UpdateError('Программа ещё работает. Нажмите «Завершить программу» и повторите обновление.') from None
            try:
                yield
            finally:
                handle.seek(0)
                msvcrt.locking(handle.fileno(), msvcrt.LK_UNLCK, 1)
        else:
            import fcntl
            try:
                fcntl.flock(handle, fcntl.LOCK_EX | fcntl.LOCK_NB)
            except OSError:
                raise UpdateError('Программа ещё работает. Завершите её и повторите обновление.') from None
            try:
                yield
            finally:
                fcntl.flock(handle, fcntl.LOCK_UN)


def durable_write(path, data):
    path.parent.mkdir(parents=True, exist_ok=True)
    with path.open('wb') as handle:
        handle.write(data)
        handle.flush()
        os.fsync(handle.fileno())


def publish(source, target):
    os.replace(source, target)


def transaction(root, desired, backup, report):
    old = {name: (root/'app'/name).read_bytes() if (root/'app'/name).exists() else None for name in FILES}
    # All backups and staged bytes must be durable before changing installed files.
    for name in FILES:
        if old[name] is not None:
            durable_write(backup/'before'/name, old[name])
        if desired[name] is not None:
            durable_write(backup/'stage'/name, desired[name])
    durable_write(backup/'manifest.json', json.dumps(report, ensure_ascii=False, indent=2).encode())
    changed = []
    try:
        for name in FILES:
            target = root/'app'/name
            target.parent.mkdir(parents=True, exist_ok=True)
            if desired[name] is None:
                target.unlink(missing_ok=True)
            else:
                publish(backup/'stage'/name, target)
            changed.append(name)
    except Exception:
        failed = []
        for name in reversed(changed):
            try:
                target = root/'app'/name
                if old[name] is None:
                    target.unlink(missing_ok=True)
                else:
                    staging = backup/'recovery'/name
                    durable_write(staging, old[name])
                    os.replace(staging, target)
            except OSError:
                failed.append(name)
        if failed:
            raise UpdateError('Обновление прервано; не удалось полностью вернуть код. Не запускайте программу. Резервная копия: '+str(backup)) from None
        raise UpdateError('Обновление прервано. Прежний код восстановлен. Резервная копия: '+str(backup)) from None


def apply(root, bundle=None):
    root = Path(root).resolve()
    bundle = Path(bundle) if bundle else Path(__file__).resolve().parent
    if not (root/'app'/'app.py').is_file():
        raise UpdateError('Выберите папку установленной программы, например E:\\AucOwner-Lab.')
    expected = json.loads((bundle/'expected.json').read_text(encoding='utf-8'))
    with instance_lock(root):
        desired = {name: (bundle/'payload'/name).read_bytes() for name in FILES}
        for name in FILES:
            if sha(desired[name]) != expected['new'][name]:
                raise UpdateError('Файлы обновления повреждены. Распакуйте весь архив заново.')
            target = root/'app'/name
            current = sha(target.read_bytes()) if target.exists() else None
            if current not in (expected['old'][name], expected['new'][name]):
                raise UpdateError('Файл '+name+' отличается от личной версии 0.4.36/0.4.37. Изменения не внесены; нужен патч под вашу версию.')
        if all((root/'app'/name).exists() and sha((root/'app'/name).read_bytes()) == expected['new'][name] for name in FILES):
            return None
        results = root/'results'
        results.mkdir(exist_ok=True)
        backup = Path(tempfile.mkdtemp(prefix='gift-update-0437-', dir=results))
        old = {name: sha((root/'app'/name).read_bytes()) if (root/'app'/name).exists() else None for name in FILES}
        transaction(root, desired, backup, {'files': list(FILES), 'old': old, 'new': expected['new'], 'root': str(root)})
        durable_write(backup/'SUCCESS', b'0.4.37\n')
        return backup


def rollback(root):
    root = Path(root).resolve()
    with instance_lock(root):
        candidates = [p for p in (root/'results').glob('gift-update-0437-*') if (p/'SUCCESS').exists() and not (p/'ROLLED_BACK').exists()]
        if not candidates:
            raise UpdateError('Резервная копия этого обновления не найдена.')
        backup = max(candidates, key=lambda p:p.stat().st_mtime_ns)
        report = json.loads((backup/'manifest.json').read_text(encoding='utf-8'))
        desired = {}
        for name in FILES:
            target = root/'app'/name
            if not target.exists() or sha(target.read_bytes()) != report['new'][name]:
                raise UpdateError('После обновления файл '+name+' был изменён. Автоматический откат остановлен, чтобы сохранить правки.')
            desired[name] = (backup/'before'/name).read_bytes() if report['old'][name] else None
            if desired[name] is not None and sha(desired[name]) != report['old'][name]:
                raise UpdateError('Резервная копия повреждена; автоматический откат отменён.')
        recovery = Path(tempfile.mkdtemp(prefix='gift-rollback-0437-', dir=root/'results'))
        transaction(root, desired, recovery, {'files':list(FILES), 'source_backup':str(backup)})
        durable_write(backup/'ROLLED_BACK', b'0.4.36\n')
        return backup


def main():
    parser = argparse.ArgumentParser()
    parser.add_argument('--root', required=True)
    parser.add_argument('--rollback', action='store_true')
    args = parser.parse_args()
    try:
        backup = rollback(args.root) if args.rollback else apply(args.root)
        print('Прежняя версия восстановлена.' if args.rollback else 'Готово: 0.4.37. Огромный подарок — в разделе «Прочее» региона RU.')
        print('Данные, настройки и ручные исключения сохранены.')
        if backup:
            print('Резервная копия кода: '+str(backup))
        else:
            print('Это обновление уже установлено.')
        return 0
    except Exception as exc:
        print(str(exc) if isinstance(exc, UpdateError) else 'Не удалось обновить программу. Проверьте права на папку и свободное место; рабочие данные не менялись.')
        return 1


if __name__ == '__main__':
    raise SystemExit(main())
