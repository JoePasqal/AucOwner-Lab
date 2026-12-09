"""Two EXBO profiles, encrypted by Windows for the local user's account."""
import json
from pathlib import Path
from market import API_BASES, LabError
from pollinations_client import _crypt


def validate_profile(value):
    if not isinstance(value,dict):raise LabError('Некорректный профиль игрового API.')
    cid=str(value.get('client_id','')).strip();secret=str(value.get('client_secret','')).strip();base=value.get('base',API_BASES[0])
    if not cid.isdigit() or not 8<=len(secret)<=250 or base not in API_BASES:
        raise LabError('Некорректные реквизиты игрового API.')
    return cid,secret,base


def load_profiles(root):
    path=Path(root)/'config'/'game-api.key'
    if not path.exists():return {},''
    try:
        raw=json.loads(_crypt(path.read_bytes(),False).decode('utf-8'))
        return {name:validate_profile(raw[name]) for name in ('main','secondary') if name in raw},''
    except Exception:
        return {},'Не удалось открыть сохранённые игровые ключи. Установите персональное обновление под своей учётной записью Windows или введите ключи в настройках.'


def save_profiles(root,profiles):
    clean={name:{'client_id':value[0],'client_secret':value[1],'base':value[2]} for name,value in profiles.items() if name in ('main','secondary')}
    for value in clean.values():validate_profile(value)
    try:
        encrypted=_crypt(json.dumps(clean).encode('utf-8'),True)
        path=Path(root)/'config'/'game-api.key';path.parent.mkdir(parents=True,exist_ok=True)
        tmp=path.with_suffix('.tmp');tmp.write_bytes(encrypted);tmp.replace(path)
    except Exception:
        raise LabError('Не удалось сохранить игровые ключи в защищённом хранилище Windows.') from None


def install_bootstrap(root,bootstrap):
    raw=json.loads(Path(bootstrap).read_text(encoding='utf-8-sig'))
    profiles={name:validate_profile(raw[name]) for name in ('main','secondary')}
    if profiles['main'][0]==profiles['secondary'][0]:raise LabError('Для двух потоков нужны разные Client ID.')
    save_profiles(root,profiles)
    loaded,error=load_profiles(root)
    if error or loaded!=profiles:raise LabError('Проверка сохранённых игровых ключей не пройдена. Повторите установку под своей учётной записью Windows.')
