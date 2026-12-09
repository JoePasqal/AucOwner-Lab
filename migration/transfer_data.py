"""Portable, offline export/import of AucOwner user state. Never overwrites existing state."""
from contextlib import contextmanager
from datetime import datetime, timezone
import argparse
import ast
import hashlib
import json
import os
from pathlib import Path, PurePosixPath
import shutil
import stat
import sys
import tempfile
import zipfile

ROOTS = ('data', 'config', 'results', 'logs')
MARKER = 'AUCOWNER_TRANSFER.json'
SCHEMA = 'aucowner-user-state-v1'


class TransferError(RuntimeError):
    pass


def safe_name(name):
    if not isinstance(name, str) or not name or '\\' in name or ':' in name or '\x00' in name:
        raise TransferError('Недопустимый путь в архиве.')
    parts = PurePosixPath(name).parts
    if name.startswith('/') or any(p in ('..', '.') or p.endswith((' ', '.')) for p in parts):
        raise TransferError('Недопустимый путь в архиве.')
    if '/'.join(parts) != name:
        raise TransferError('Неоднозначный путь в архиве.')
    for part in parts:
        if part.split('.')[0].upper() in {'CON', 'PRN', 'AUX', 'NUL', *('COM'+str(i) for i in range(1,10)), *('LPT'+str(i) for i in range(1,10))}:
            raise TransferError('Зарезервированное имя Windows в архиве.')
    if not (len(parts) > 1 and parts[0] in ROOTS or len(parts) == 1 and name.lower().endswith('.log')):
        raise TransferError('Архив содержит файлы вне данных и логов программы.')
    return parts


def is_link(path):
    info = path.lstat()
    return stat.S_ISLNK(info.st_mode) or bool(getattr(info, 'st_file_attributes', 0) & 0x400)


@contextmanager
def instance_lock(root):
    path = root / 'temp' / 'app.lock'
    path.parent.mkdir(parents=True, exist_ok=True)
    with path.open('a+b') as handle:
        handle.seek(0, 2)
        if handle.tell() == 0:
            handle.write(b'0'); handle.flush()
        handle.seek(0)
        try:
            if os.name == 'nt':
                import msvcrt
                msvcrt.locking(handle.fileno(), msvcrt.LK_NBLCK, 1)
            else:
                import fcntl
                fcntl.flock(handle.fileno(), fcntl.LOCK_EX | fcntl.LOCK_NB)
        except OSError:
            raise TransferError('Программа работает или папка заблокирована. Нажмите «Завершить программу» и повторите.') from None
        try:
            yield
        finally:
            handle.seek(0)
            if os.name == 'nt':
                msvcrt.locking(handle.fileno(), msvcrt.LK_UNLCK, 1)
            else:
                fcntl.flock(handle.fileno(), fcntl.LOCK_UN)


def source_files(root):
    result = []
    for name in ROOTS:
        top = root / name
        if not top.exists():
            continue
        if is_link(top) or not top.is_dir():
            raise TransferError('Ожидалась обычная папка данных: ' + name)
        for parent, folders, files in os.walk(top, followlinks=False):
            for folder in list(folders):
                path = Path(parent) / folder
                if is_link(path):
                    raise TransferError('В данных обнаружена ссылка или junction; экспорт отменён: ' + str(path))
                if name == 'results' and path.parent == top and folder.startswith('code-backup-'):
                    folders.remove(folder)
            for filename in files:
                path = Path(parent) / filename
                if is_link(path) or not path.is_file():
                    raise TransferError('В данных обнаружен нестандартный файл: ' + str(path))
                if filename.endswith(('.tmp', '.lock')):
                    continue
                result.append(path)
    for path in root.glob('*.log'):
        if is_link(path) or not path.is_file():
            raise TransferError('Лог должен быть обычным файлом.')
        result.append(path)
    return sorted(result)


def code_identity(root):
    """Record installed source hashes for comparison; never import or restore its code."""
    app = root / 'app'
    version = None
    try:
        tree = ast.parse((app / 'app.py').read_text(encoding='utf-8-sig'))
        for node in tree.body:
            if isinstance(node, ast.Assign) and any(isinstance(t, ast.Name) and t.id == 'VERSION' for t in node.targets):
                if isinstance(node.value, ast.Constant) and isinstance(node.value.value, str):
                    version = node.value.value
    except (OSError, ValueError, SyntaxError):
        pass
    hashes = {}
    for parent, folders, files in os.walk(app, followlinks=False):
        folders[:] = [f for f in folders if f != '__pycache__' and not is_link(Path(parent)/f)]
        for name in files:
            path = Path(parent)/name
            if path.suffix.lower() in ('.py','.js','.css','.html','.json') and not is_link(path):
                hashes[path.relative_to(app).as_posix()] = hashlib.sha256(path.read_bytes()).hexdigest()
    return {'version':version, 'source_sha256':hashes}


def export_data(root, output):
    root, output = Path(root).resolve(), Path(output).resolve()
    if not (root / 'app' / 'app.py').is_file():
        raise TransferError('Выберите корень установленной программы: внутри должна быть папка app с app.py.')
    if output.exists():
        raise TransferError('Выходной архив уже существует. Выберите новое имя.')
    if any(output.is_relative_to(root / part) for part in (*ROOTS, 'temp', 'cache', 'app', '.venv', 'runtime')):
        raise TransferError('Сохраняйте экспорт вне папок данных, кода и окружения программы.')
    output.parent.mkdir(parents=True, exist_ok=True)
    with instance_lock(root):
        paths = source_files(root)
        if not paths:
            raise TransferError('В выбранной установке нет данных или логов для экспорта.')
        descriptor, name = tempfile.mkstemp(prefix='aucowner-export-', suffix='.tmp', dir=output.parent)
        os.close(descriptor)
        temporary = Path(name)
        try:
            records = []
            with zipfile.ZipFile(temporary, 'w', compression=zipfile.ZIP_DEFLATED, allowZip64=True) as archive:
                for path in paths:
                    relative = path.relative_to(root).as_posix()
                    safe_name(relative)
                    before = path.stat()
                    digest = hashlib.sha256()
                    size = 0
                    with path.open('rb') as source, archive.open(relative, 'w', force_zip64=True) as target:
                        for block in iter(lambda: source.read(1024*1024), b''):
                            digest.update(block); size += len(block); target.write(block)
                    after = path.stat()
                    if (before.st_mtime_ns, before.st_size) != (after.st_mtime_ns, after.st_size) or size != before.st_size:
                        raise TransferError('Файл изменился во время экспорта. Повторите после завершения всех процессов: ' + relative)
                    records.append({'path': relative, 'size': size, 'sha256': digest.hexdigest(), 'mtime_ns': before.st_mtime_ns})
                manifest = {'schema': SCHEMA, 'created_utc': datetime.now(timezone.utc).isoformat(), 'installed_code':code_identity(root),
                            'files': records, 'excluded': ['app', '.venv', 'runtime', 'cache', 'temp', 'results/code-backup-*']}
                archive.writestr(MARKER, json.dumps(manifest, ensure_ascii=False, indent=2))
            with temporary.open('r+b') as handle:
                handle.flush(); os.fsync(handle.fileno())
            if output.exists():
                raise TransferError('Выходной архив уже появился. Выберите другое имя.')
            temporary.replace(output)
            return {'archive': str(output), 'files': len(records), 'bytes': sum(r['size'] for r in records)}
        finally:
            temporary.unlink(missing_ok=True)


def read_manifest(archive):
    infos = archive.infolist()
    if len(infos) > 100001 or len({x.filename.casefold() for x in infos}) != len(infos):
        raise TransferError('Слишком много файлов либо повторяющиеся имена в архиве.')
    if MARKER not in archive.namelist() or archive.getinfo(MARKER).file_size > 64*1024**2:
        raise TransferError('Это не архив экспорта AucOwner либо его оглавление повреждено.')
    manifest = json.loads(archive.read(MARKER))
    if not isinstance(manifest, dict) or manifest.get('schema') != SCHEMA or not isinstance(manifest.get('files'), list):
        raise TransferError('Неизвестная схема архива переноса.')
    records = manifest['files']
    if len(records) != len(infos)-1 or len({r['path'].casefold() for r in records}) != len(records):
        raise TransferError('Состав архива не совпадает с оглавлением.')
    for record in records:
        safe_name(record['path'])
        info = archive.getinfo(record['path'])
        if info.is_dir() or stat.S_IFMT(info.external_attr >> 16) not in (0, stat.S_IFREG):
            raise TransferError('Ссылки и специальные файлы в архиве запрещены.')
        if isinstance(record['size'], bool) or not isinstance(record['size'], int) or record['size'] < 0 or info.file_size != record['size']:
            raise TransferError('Некорректный размер файла в архиве.')
        if not isinstance(record['sha256'], str) or len(record['sha256']) != 64:
            raise TransferError('Некорректная контрольная сумма.')
    return records


def validate_journal(stage):
    path = stage / 'data' / 'purchases-sales.json'
    if not path.exists():
        return
    reference = Path(__file__).resolve().parents[1] / 'files'
    sys.path.insert(0, str(reference))
    from trades import TradeBook
    try:
        TradeBook._parse(json.loads(path.read_text(encoding='utf-8-sig')))
    except Exception:
        raise TransferError('В экспортированном журнале есть повреждения. Автоматический перенос остановлен; исходные данные не менялись.') from None


def import_data(root, source):
    root, source = Path(root).resolve(), Path(source).resolve()
    root.mkdir(parents=True, exist_ok=True)
    with instance_lock(root), zipfile.ZipFile(source) as archive:
        records = read_manifest(archive)
        if not records:
            raise TransferError('Архив не содержит данных.')
        tops = sorted({safe_name(r['path'])[0] for r in records})
        for top in tops:
            if (root / top).exists() or (root / top).is_symlink():
                raise TransferError('В целевой папке уже есть ' + top + '. Выберите отдельную чистую установку; существующие данные не перезаписываются.')
        required = sum(r['size'] for r in records)
        if shutil.disk_usage(root).free < required + 10*1024**2:
            raise TransferError('Недостаточно свободного места для переноса.')
        stage = Path(tempfile.mkdtemp(prefix='.aucowner-import-', dir=root))
        preserve_stage = False
        moved = []
        try:
            for record in records:
                target = stage.joinpath(*safe_name(record['path']))
                target.parent.mkdir(parents=True, exist_ok=True)
                digest = hashlib.sha256(); size = 0
                with archive.open(record['path']) as src, target.open('wb') as dst:
                    for block in iter(lambda: src.read(1024*1024), b''):
                        digest.update(block); size += len(block); dst.write(block)
                    dst.flush(); os.fsync(dst.fileno())
                if size != record['size'] or digest.hexdigest() != record['sha256']:
                    raise TransferError('Контрольная сумма не совпала. Данные не установлены: ' + record['path'])
            validate_journal(stage)
            try:
                for top in tops:
                    if (root / top).exists():
                        raise TransferError('Целевая папка изменилась во время переноса. Существующие данные не перезаписаны.')
                    (stage / top).replace(root / top)
                    moved.append(top)
            except Exception:
                for top in reversed(moved):
                    try:
                        (root / top).replace(stage / top)
                    except OSError:
                        preserve_stage = True
                if preserve_stage:
                    raise TransferError('Перенос прерван; часть скопированных файлов и временная папка сохранены для проверки: ' + str(stage)) from None
                raise
            return {'root': str(root), 'files': len(records), 'bytes': required}
        finally:
            if not preserve_stage:
                shutil.rmtree(stage)


def main():
    parser = argparse.ArgumentParser(description='Перенос данных AucOwner без перезаписи существующей базы.')
    parser.add_argument('action', choices=['export', 'import'])
    parser.add_argument('--root', required=True)
    parser.add_argument('--archive', required=True)
    args = parser.parse_args()
    try:
        result = export_data(args.root, args.archive) if args.action == 'export' else import_data(args.root, args.archive)
        print('Готово. Файлов: ' + str(result['files']) + '. Данных: ' + str(result['bytes']) + ' байт.')
        print(result.get('archive', result.get('root')))
        return 0
    except Exception as exc:
        message = str(exc) if isinstance(exc, TransferError) else 'Не удалось выполнить перенос. Проверьте архив, доступ к папке и свободное место. Исходный архив сохранён.'
        print(message, file=sys.stderr)
        return 1


if __name__ == '__main__':
    raise SystemExit(main())
