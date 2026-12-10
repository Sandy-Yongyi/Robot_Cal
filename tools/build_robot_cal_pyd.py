"""Build the Robot_Cal application with four editable SDK modules."""

import importlib.machinery
import json
import os
from pathlib import Path
import shutil
import subprocess
import sys
from datetime import datetime

from build_sdk import developer_environment


ROOT = Path(__file__).resolve().parents[1]
OPEN_MODULES = {
    '_internal/dataprocess/complete_workpiece/CabinetTypeRecognizer.py',
    '_internal/formats/FrameQueueManager.py',
    '_internal/lidar/LidarAcquisitionProcess.py',
    '_internal/lidar/LidarAcquisitionStrategies.py',
}


def main():
    if sys.platform != 'win32':
        raise RuntimeError('This build requires Windows and the Visual Studio C++ toolchain')
    output = ROOT / 'output' / datetime.now().strftime('Robot_Cal_pyd_%Y%m%d_%H%M%S')
    output.mkdir(parents=True, exist_ok=False)
    build = output / '_build'
    build.mkdir()
    sdk = ROOT / 'acquisition_sdk'
    sources = sorted(path for path in sdk.rglob('*.py') if path.relative_to(sdk).as_posix() not in OPEN_MODULES)
    # Relative paths keep Cython and MSVC from nesting absolute paths in the object directory.
    source_paths = [path.relative_to(ROOT).as_posix() for path in sources]
    setup = build / 'setup.py'
    setup.write_text(
        'from setuptools import setup, Extension\n'
        'from Cython.Build import cythonize\n'
        f'sources = {source_paths!r}\n'
        'from pathlib import Path\n'
        'extensions = [Extension(".".join(Path(p).with_suffix("").parts), [p]) for p in sources]\n'
        'setup(ext_modules=cythonize(extensions, compiler_directives={"language_level": 3, "annotation_typing": False}, '
        f'build_dir={str((build / "cython").relative_to(ROOT))!r}))\n', encoding='utf-8',
    )
    environment = developer_environment()
    environment['DISTUTILS_USE_SDK'] = '1'
    command = [sys.executable, str(setup), 'build_ext', '--build-lib', str(output), '--build-temp', str((build / 'temp').relative_to(ROOT))]
    with (build / 'build.log').open('wb') as stream:
        subprocess.run(command, cwd=ROOT, env=environment, stdout=stream, stderr=subprocess.STDOUT, check=True)
    for folder in ('control', 'model', 'view', 'lib'):
        shutil.copytree(ROOT / folder, output / folder, ignore=shutil.ignore_patterns('__pycache__', '*.pyc'))
    for name in ('main.py', 'requirements.txt', 'README.md', 'README_DEVELOPER.md', 'python311.dll'):
        if (ROOT / name).exists():
            shutil.copy2(ROOT / name, output / name)
    for path in sdk.rglob('*'):
        relative = path.relative_to(sdk)
        if not path.is_file() or '__pycache__' in relative.parts:
            continue
        if path.suffix == '.py' and relative.as_posix() not in OPEN_MODULES:
            continue
        if path.suffix in ('.pyc', '.pyd', '.c', '.cpp'):
            continue
        target = output / 'acquisition_sdk' / relative
        target.parent.mkdir(parents=True, exist_ok=True)
        shutil.copy2(path, target)
    actual = {path.relative_to(output / 'acquisition_sdk').as_posix() for path in (output / 'acquisition_sdk').rglob('*.py')}
    assert actual == OPEN_MODULES, actual
    assert len(list((output / 'acquisition_sdk').rglob('*.pyd'))) == len(sources)
    smoke = 'import acquisition_sdk; from acquisition_sdk import ' + ', '.join([
        'LidarAcquisitionProcess', 'CabinetTypeRecognizer', 'FrameQueueManager', 'DataFindBlocks', 'BlockData', 'PlcManager',
        'CabinetPointCloudRecognizer', 'load_txt_cloud',
    ])
    subprocess.run([sys.executable, '-c', smoke], cwd=output, env={**os.environ, 'PYTHONPATH': str(output)}, check=True)
    (output / 'build_manifest.json').write_text(json.dumps({
        'python': sys.version, 'extension_suffix': importlib.machinery.EXTENSION_SUFFIXES[0],
        'open_sdk_modules': sorted(OPEN_MODULES), 'compiled_modules': len(sources),
    }, indent=2), encoding='utf-8')
    shutil.copy2(build / 'build.log', output / 'build.log')
    if build.resolve().parent != output.resolve() or output.resolve().parent != (ROOT / 'output').resolve():
        raise RuntimeError('Unexpected build cleanup path')
    shutil.rmtree(build)
    print(output)


if __name__ == '__main__':
    main()
