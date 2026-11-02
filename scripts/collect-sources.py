"""Collect exact Debian corresponding sources from the release image before distribution."""
import hashlib
import json
from pathlib import Path
import subprocess

destination = Path('/sources')
destination.mkdir(exist_ok=True)
for source_list in Path('/etc/apt/sources.list.d').glob('*.sources'):
    source_list.write_text(source_list.read_text().replace('Types: deb\n', 'Types: deb deb-src\n'))
subprocess.run(['apt-get', 'update'], check=True)
packages = subprocess.check_output(['dpkg-query', '-W', '-f=${binary:Package}\t${Version}\t${source:Package}\t${source:Version}\n'], text=True)
(destination / 'installed-packages.tsv').write_text(packages)
sources = sorted({tuple(line.split('\t')[2:]) for line in packages.splitlines()})
for index, (name, version) in enumerate(sources, 1):
    folder = destination / name
    folder.mkdir(exist_ok=True)
    print(f'[{index}/{len(sources)}] {name}={version}', flush=True)
    subprocess.run(['apt-get', '-o', 'APT::Sandbox::User=root', 'source', '--download-only', '--only-source', f'{name}={version}'], cwd=folder, check=True)
manifest = {}
for path in sorted(destination.rglob('*')):
    if path.is_file():
        with path.open('rb') as file:
            manifest[str(path.relative_to(destination))] = hashlib.file_digest(file, 'sha256').hexdigest()
(destination / 'SHA256SUMS.json').write_text(json.dumps(manifest, indent=2) + '\n')
print(f'Collected {len(sources)} exact Debian source packages.', flush=True)
