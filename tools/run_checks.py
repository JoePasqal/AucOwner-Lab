"""Run shipped checks in an extracted audit copy without live auction credentials."""
import ast
import os
from pathlib import Path
import shutil
import subprocess
import sys


def main():
    root = Path(__file__).resolve().parent.parent
    source = root / 'files'
    for path in source.rglob('*.py'):
        ast.parse(path.read_text(encoding='utf-8-sig'), filename=str(path))
    print('Python syntax OK', flush=True)

    env = os.environ.copy()
    env['PYTHONPATH'] = os.pathsep.join([str(source), str(source / 'tests')])
    env['PYTHONIOENCODING'] = 'utf-8'
    commands = [
        ([sys.executable, '-m', 'unittest', 'discover', '-s', 'migration/tests', '-q'], root),
        ([sys.executable, '-m', 'unittest', 'discover', '-s', 'update/tests', '-q'], root),
        ([sys.executable, '-m', 'unittest', 'discover', '-s', 'tests', '-q'], source),
        ([sys.executable, 'verification/balance_http.py'], root),
        ([sys.executable, 'verification/watch_http.py'], root),
    ]
    node = shutil.which('node')
    if node:
        commands.extend(([node, '--check', str(path)], root)
                        for path in sorted((source / 'web').glob('*.js')))
        commands.extend([
            ([node, 'verification/balance_ui.cjs'], root),
            ([node, 'verification/watch_ui.cjs'], root),
            ([node, 'verification/boost_ui.cjs'], root),
            ([node, 'verification/selection_ui.cjs'], root),
        ])
    else:
        print('SKIP JavaScript syntax and simulated UI checks: Node.js unavailable.', flush=True)

    failed = 0
    for command, cwd in commands:
        print('\nRUN ' + ' '.join(command), flush=True)
        result = subprocess.run(command, cwd=cwd, env=env)
        if result.returncode:
            failed += 1
            print('FAILED, exit code ' + str(result.returncode), flush=True)
    print('\nFailed commands: ' + str(failed), flush=True)
    return 1 if failed else 0


if __name__ == '__main__':
    raise SystemExit(main())
