"""Copy dedicated, namespace-read-only worker credentials to the manager, never to Git."""
import argparse
import base64
import json
import subprocess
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


def require_direct_writer(context):
    resources = kubectl(context, ['api-resources', '--api-group=secrets.hashicorp.com', '-o', 'name'])
    if 'vaultstaticsecrets.secrets.hashicorp.com' not in resources.splitlines():
        return
    managed = json.loads(kubectl(context, ['-n', 'platform', 'get', 'vaultstaticsecrets.secrets.hashicorp.com',
                                          '-o', 'json']))['items']
    targets = {'recovery-worker-stop-eks-a', 'recovery-worker-stop-eks-b'}
    if any(item['spec']['destination']['name'] in targets for item in managed):
        raise SystemExit('Worker stop credentials are managed by VSO; update Vault instead of the manager Secret')


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--manager-context', required=True)
    parser.add_argument('--eks-a-context', required=True)
    parser.add_argument('--eks-b-context', required=True)
    args = parser.parse_args()
    manager = args.manager_context
    endpoints = {cluster: server(getattr(args, cluster.replace('-', '_') + '_context'))
                 for cluster in ('eks-a', 'eks-b')}
    if len({server(manager), *endpoints.values()}) != 3:
        raise SystemExit('Manager, eks-a and eks-b must target three distinct APIs')
    require_direct_writer(manager)
    credentials = []
    for cluster in ('eks-a', 'eks-b'):
        context = getattr(args, cluster.replace('-', '_') + '_context')
        # This SA and its minimum Role/Binding must be synced through gpu-eks-scheduling first.
        kubectl(context, ['-n', 'training', 'get', 'serviceaccount', 'recovery-worker-stop', '-o', 'name'])
        # Explicit legacy SA token: persistent machine credential, scoped to the dedicated read-only SA.
        # Kept out of Git. Replace/revoke it when the worker is recreated or access is retired.
        source = dict(apiVersion='v1', kind='Secret',
                      metadata=dict(name='recovery-worker-stop-token', namespace='training',
                                    annotations={'kubernetes.io/service-account.name': 'recovery-worker-stop'}),
                      type='kubernetes.io/service-account-token')
        kubectl(context, ['apply', '-f', '-'], source)
        import time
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
    # Both worker credentials must pass before changing either manager Secret.
    require_direct_writer(manager)
    for credential in credentials:
        kubectl(manager, ['apply', '-f', '-'], credential)
        print(credential['metadata']['name'] + ': registered; values not printed')


if __name__ == '__main__':
    main()
