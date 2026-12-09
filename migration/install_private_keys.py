"""Explicit offline installation of the owner's bundled profiles using Windows DPAPI."""
import argparse
from datetime import datetime
import json
import os
from pathlib import Path
import shutil
import sys
import uuid

sys.path.insert(0, str(Path(__file__).resolve().parent))
from transfer_data import TransferError, instance_lock, is_link


def install_keys(root, private_dir=None):
    if os.name != 'nt':
        raise TransferError('Защищённая установка ключей доступна только на Windows.')
    root = Path(root).resolve()
    if not (root / 'app' / 'app.py').is_file():
        raise TransferError('Выберите установленную программу с папкой app.')
    bundle = Path(__file__).resolve().parents[1]
    private_dir = Path(private_dir) if private_dir is not None else bundle / 'private'
    # Use the included, known credential storage implementation. No HTTP requests.
    sys.path.insert(0, str(bundle / 'files'))
    from api_credentials import install_bootstrap as game_install, load_profiles, validate_profile
    from pollinations_client import install_bootstrap as ai_install, Pollinations, valid_model, _crypt
    import re
    game_path = private_dir / 'game-api-bootstrap.json'
    ai_path = private_dir / 'pollinations-bootstrap.json'
    game = json.loads(game_path.read_text(encoding='utf-8-sig'))
    for kind in ('main', 'secondary'):
        validate_profile(game[kind])
    ai = json.loads(ai_path.read_text(encoding='utf-8-sig'))
    if not re.fullmatch(r'sk_[A-Za-z0-9_-]{12,240}', ai['api_key']):
        raise TransferError('Непригодный файл ИИ-реквизитов.')
    valid_model(ai.get('model', 'openai/gpt-5.4-nano'))
    names = ('game-api.key', 'pollinations.key', 'pollinations.json')
    with instance_lock(root):
        config = root / 'config'
        if any(path.exists() and is_link(path) for path in (config, root / 'results')):
            raise TransferError('Папки ключей и резервных копий должны быть обычными папками, без ссылок.')
        config.mkdir(exist_ok=True)
        backup = root / 'results' / ('keys-backup-' + datetime.now().strftime('%Y%m%d-%H%M%S-') + uuid.uuid4().hex[:8])
        backup.mkdir(parents=True)
        existed = []
        for name in names:
            path = config / name
            if path.exists():
                if path.is_symlink() or not path.is_file():
                    raise TransferError('Некорректный файл настроек ключей.')
                shutil.copyfile(path, backup / name)
                existed.append(name)
        try:
            game_install(root, game_path)
            ai_install(root, ai_path)
            profiles, error = load_profiles(root)
            if error or set(profiles) != {'main', 'secondary'} or not Pollinations(root).status()['configured']:
                raise TransferError('Не удалось проверить защищённое сохранение ключей.')
            if _crypt((config / 'pollinations.key').read_bytes(), False).decode('utf-8') != ai['api_key']:
                raise TransferError('Не удалось проверить сохранённый ИИ-ключ.')
        except Exception:
            restore_failed = False
            for name in names:
                path = config / name
                try:
                    if name in existed:
                        temp = path.with_name(path.name + '.restore.tmp')
                        shutil.copyfile(backup / name, temp)
                        temp.replace(path)
                    else:
                        path.unlink(missing_ok=True)
                except OSError:
                    restore_failed = True
            if restore_failed:
                raise TransferError('Установка ключей прервана, автоматический откат не завершён. Программа должна оставаться выключенной. Сохранённые прежние файлы: ' + str(backup)) from None
            raise TransferError('Установка ключей не завершена. Прежние настройки восстановлены; резервная копия: ' + str(backup)) from None
        return backup


def main():
    parser = argparse.ArgumentParser()
    parser.add_argument('--root', required=True)
    args = parser.parse_args()
    try:
        backup = install_keys(args.root)
        print('Оба игровых профиля и ключ ИИ сохранены с защитой Windows. Проверка через интернет не выполнялась.')
        print('Предыдущие настройки: ' + str(backup))
        return 0
    except Exception as exc:
        print(str(exc) if isinstance(exc, TransferError) else 'Не удалось установить ключи. Проверьте комплект файлов и права Windows.', file=sys.stderr)
        return 1


if __name__ == '__main__':
    raise SystemExit(main())
