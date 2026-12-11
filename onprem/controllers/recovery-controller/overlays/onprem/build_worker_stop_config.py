"""Build runtime config from mounted worker credentials without embedding tokens."""
import json
from pathlib import Path
import ssl
import sys
from urllib.parse import urlsplit


def build(template, credential_root):
    config = json.loads(Path(template).read_text())
    root = Path(credential_root)
    workers = {}
    clusters = ['eks-a', 'eks-b', 'eks-c']
    for cluster in clusters:
        folder = root / cluster
        server = (folder / 'server').read_text().strip()
        url = urlsplit(server)
        if (url.scheme != 'https' or not url.hostname or url.username or url.password
                or url.path not in ('', '/') or url.query or url.fragment):
            raise ValueError(f'{cluster}: invalid HTTPS server')
        if not (folder / 'token').read_text().strip():
            raise ValueError(f'{cluster}: empty token')
        ssl.create_default_context(cafile=str(folder / 'ca.crt'))
        workers[cluster] = dict(server=server, ca_file=str(folder / 'ca.crt'),
                                token_file=str(folder / 'token'))
    if config.get('worker_stop_input') != {'enabled': True}:
        raise ValueError('worker_stop_input template must explicitly enable the input')
    vpn = config.get('vpn_hold', {})
    if vpn.get('enabled') is not True or vpn.get('contracts_confirmed') is not True:
        raise ValueError('vpn_hold must explicitly enable stop and resume with confirmed contracts')
    config['worker_stop_input']['workers'] = workers
    return config


if __name__ == '__main__':
    Path(sys.argv[3]).write_text(json.dumps(build(sys.argv[1], sys.argv[2]), indent=2) + '\n')
