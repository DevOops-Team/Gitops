"""Prepare namespace-read-only worker credentials for the manager or Vault."""
import argparse
import base64
import json
import os
from pathlib import Path
import subprocess
import time
from urllib.parse import urlsplit


def kubectl(context, args, body=None):
    result = subprocess.run(['kubectl', '--context', context, *args],
                            input=json.dumps(body) if body is not None else None,
                            capture_output=True, text=True)
    if result.returncode:
        raise SystemExit(f'kubectl failed for context {context}; check context, RBAC and API access')
    return result.stdout


def server(context):
    config = json.loads(kubectl(context, ['config', 'view', '--minify', '-o', 'json']))
    value = config['clusters'][0]['cluster']['server']
    parsed = urlsplit(value)
    if parsed.scheme != 'https' or not parsed.hostname or parsed.username or parsed.password:
        raise SystemExit('A trusted HTTPS Kubernetes API endpoint is required')
    return value


def require_direct_writer(context, clusters):
    resources = kubectl(context, ['api-resources', '--api-group=secrets.hashicorp.com', '-o', 'name'])
    if 'vaultstaticsecrets.secrets.hashicorp.com' not in resources.splitlines():
        return
    managed = json.loads(kubectl(context, ['-n', 'platform', 'get', 'vaultstaticsecrets.secrets.hashicorp.com',
                                          '-o', 'json']))['items']
    targets = {f'recovery-worker-stop-{cluster}' for cluster in clusters}
    if any(item['spec']['destination']['name'] in targets for item in managed):
        raise SystemExit('Worker stop credentials are managed by VSO; update Vault instead of the manager Secret')


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--manager-context', required=True)
    parser.add_argument('--eks-a-context', required=True)
    parser.add_argument('--eks-b-context', required=True)
    parser.add_argument('--eks-c-context')
    parser.add_argument('--export-dir', type=Path,
                        help='new private directory for Vault KV JSON files (no manager Secret writes)')
    args = parser.parse_args()
    manager = args.manager_context
    contexts = {'eks-a': args.eks_a_context, 'eks-b': args.eks_b_context}
    if args.eks_c_context:
        contexts['eks-c'] = args.eks_c_context
    endpoints = {cluster: server(context) for cluster, context in contexts.items()}
    if len({server(manager), *endpoints.values()}) != len(contexts) + 1:
        raise SystemExit('Manager and selected EKS contexts must target distinct APIs')
    if args.export_dir is None:
        require_direct_writer(manager, contexts)
    elif args.export_dir.exists() or args.export_dir.is_symlink():
        raise SystemExit('--export-dir must be a new directory')
    credentials = []
    for cluster, context in contexts.items():
        # This SA and its minimum Role/Binding must be synced through gpu-eks-scheduling first.
        kubectl(context, ['-n', 'training', 'get', 'serviceaccount', 'recovery-worker-stop', '-o', 'name'])
        # Explicit legacy SA token: persistent machine credential, scoped to the dedicated read-only SA.
        # Kept out of Git. Replace/revoke it when the worker is recreated or access is retired.
        source = dict(apiVersion='v1', kind='Secret',
                      metadata=dict(name='recovery-worker-stop-token', namespace='training',
                                    annotations={'kubernetes.io/service-account.name': 'recovery-worker-stop'}),
                      type='kubernetes.io/service-account-token')
        kubectl(context, ['apply', '-f', '-'], source)
        for attempt in range(30):
            data = json.loads(kubectl(context, ['-n', 'training', 'get', 'secret',
                                               'recovery-worker-stop-token', '-o', 'json'])).get('data', {})
            if data.get('token') and data.get('ca.crt'):
                break
            time.sleep(1)
        else:
            raise SystemExit(f'{cluster}: service account token was not populated')
        # Verify the copied identity can perform exactly the reads needed by WorkerAPI.
        config = dict(apiVersion='v1', kind='Config',
                      clusters=[dict(name='worker', cluster={'server': endpoints[cluster],
                                      'certificate-authority-data': data['ca.crt']})],
                      users=[dict(name='reader', user={'token': base64.b64decode(data['token']).decode()})],
                      contexts=[dict(name='worker', context={'cluster': 'worker', 'user': 'reader'})],
                      **{'current-context': 'worker'})
        for verb, resource in [('get', 'jobsets.jobset.x-k8s.io'), ('list', 'workloads.kueue.x-k8s.io'),
                               ('list', 'pods')]:
            result = subprocess.run(['kubectl', '--kubeconfig=/dev/stdin', '-n', 'training',
                                     'auth', 'can-i', verb, resource], input=json.dumps(config),
                                    capture_output=True, text=True)
            if result.returncode or result.stdout.strip() != 'yes':
                raise SystemExit(f'{cluster}: read permission verification failed')
        for verb, resource in [('delete', 'jobsets.jobset.x-k8s.io'), ('patch', 'nodes'),
                               ('get', 'secrets'), ('list', 'secrets'),
                               ('delete', 'workloads.kueue.x-k8s.io'), ('delete', 'pods')]:
            result = subprocess.run(['kubectl', '--kubeconfig=/dev/stdin', '-n', 'training',
                                     'auth', 'can-i', verb, resource], input=json.dumps(config),
                                    capture_output=True, text=True)
            if result.returncode != 1 or result.stdout.strip() != 'no':
                raise SystemExit(f'{cluster}: forbidden operation was not explicitly denied; refusing to copy credential')
        credentials.append(dict(apiVersion='v1', kind='Secret',
                                metadata=dict(name=f'recovery-worker-stop-{cluster}', namespace='platform'),
                                type='Opaque', data={'token': data['token'], 'ca.crt': data['ca.crt'],
                                'server': base64.b64encode(endpoints[cluster].encode()).decode()}))
    # All selected credentials must pass before exporting or changing manager Secrets.
    if args.export_dir is not None:
        args.export_dir.mkdir(mode=0o700)
        for credential in credentials:
            name = credential['metadata']['name']
            values = {key: base64.b64decode(value, validate=True).decode('utf-8')
                      for key, value in credential['data'].items()}
            path = args.export_dir / f'{name}.json'
            fd = os.open(path, os.O_WRONLY | os.O_CREAT | os.O_EXCL, 0o600)
            with os.fdopen(fd, 'w') as output:
                json.dump(values, output)
                output.write('\n')
            print(name + ': ready for Vault import; values not printed')
        return

    require_direct_writer(manager, contexts)
    for credential in credentials:
        kubectl(manager, ['apply', '-f', '-'], credential)
        print(credential['metadata']['name'] + ': registered; values not printed')


if __name__ == '__main__':
    main()
