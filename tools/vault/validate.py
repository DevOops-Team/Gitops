"""Vault 매니페스트를 공식 고정 chart의 CRD schema와 인계 안전 계약으로 검증한다.

클러스터 접속 없음. 필요: PyYAML, jsonschema, kustomize 또는 kubectl.
"""
import io
from pathlib import Path
import shutil
import subprocess
import tarfile
import urllib.request

import jsonschema
import yaml


ROOT = Path(__file__).resolve().parents[2]


def build(path):
    command = ['kustomize', 'build'] if shutil.which('kustomize') else ['kubectl', 'kustomize']
    output = subprocess.check_output(command + [str(ROOT / path)], text=True)
    return [doc for doc in yaml.safe_load_all(output) if doc]


def main():
    app = yaml.safe_load((ROOT / 'bootstrap/onprem/applications/gpu-vault-operator.yaml').read_text())
    source = app['spec']['sources'][0]
    assert source['repoURL'] == 'https://helm.releases.hashicorp.com'
    version = source['targetRevision']
    url = f'https://helm.releases.hashicorp.com/vault-secrets-operator-{version}.tgz'
    with urllib.request.urlopen(url, timeout=30) as response:
        chart = response.read()
    schemas = {}
    with tarfile.open(fileobj=io.BytesIO(chart), mode='r:gz') as archive:
        for member in archive.getmembers():
            if '/crds/' not in member.name or not member.name.endswith(('.yaml', '.yml')):
                continue
            stream = archive.extractfile(member)
            if stream is None:
                continue
            for crd in yaml.safe_load_all(stream):
                if not crd or crd.get('kind') != 'CustomResourceDefinition':
                    continue
                for entry in crd['spec']['versions']:
                    schemas[(crd['spec']['names']['kind'], entry['name'])] = entry['schema']['openAPIV3Schema']

    docs = []
    for path in ['common', 'backend-db', 'collector-db', 'cloudflare-dns', 'worker-kubeconfigs', 'recovery-worker-stop', 'ghcr-pull', 'hold-operator', 'backend-operator-db', 'eks-runner']:
        docs.extend(build(f'onprem/platform/vault/{path}'))
    for path in ['connections', 'alertmanager', 'grafana', 'postgres-exporter', 'ghcr-pull',
                 'tempo-s3-cert', 'loki-s3-cert', 'mimir-s3-cert', 'site-evidence-cert']:
        docs.extend(build(f'monitoring/onprem/vault/{path}'))
    count = 0
    for doc in docs:
        if doc['apiVersion'].startswith('secrets.hashicorp.com/'):
            schema = schemas[(doc['kind'], doc['apiVersion'].split('/')[1])]
            jsonschema.Draft7Validator(schema).validate(doc)
            count += 1
        if doc['kind'] == 'VaultConnection':
            assert doc['spec']['address'] == 'https://vault.devoops.internal:8200'
            assert doc['spec']['skipTLSVerify'] is False
            assert doc['spec']['caCertSecretRef'] == 'vault-vm-ca'
        if doc['kind'] == 'VaultDynamicSecret':
            name = doc['metadata']['name']
            assert name in ('backend-db-sync', 'backend-operator-db-sync')
            secret = name.removesuffix('-sync')
            assert doc['metadata']['namespace'] == 'platform'
            assert doc['spec']['vaultAuthRef'] == name
            assert doc['spec']['mount'] == 'database-backend'
            assert doc['spec']['path'] == 'static-creds/' + secret
            assert doc['spec']['allowStaticCreds'] is True
            assert doc['spec']['refreshAfter'] == '30s'
            assert doc['spec']['rolloutRestartTargets'] == [{'kind': 'Deployment', 'name': 'backend'}]
            assert doc['spec']['destination']['create'] is False
            assert doc['spec']['destination']['name'] == secret
            transform = doc['spec']['destination']['transformation']
            assert transform['excludeRaw'] is True and transform['excludes'] == ['.*']
            key = 'PGPASSWORD' if secret == 'backend-db' else 'OPERATOR_DATABASE_URL'
            assert set(transform['templates']) == {key}
        if doc['kind'] == 'VaultStaticSecret':
            if doc['metadata']['name'] == 'hold-operator-sync':
                assert doc['metadata']['namespace'] == 'platform'
                assert doc['spec']['destination']['create'] is True
                assert doc['spec']['destination']['overwrite'] is False
                assert doc['spec']['destination']['type'] == 'Opaque'
                transform = doc['spec']['destination']['transformation']
                assert transform['excludes'] == ['.*']
                assert set(transform['templates']) == {'backend-token', 'htpasswd'}
            elif doc['metadata']['name'] == 'backend-operator-db-sync':
                assert doc['metadata']['namespace'] == 'platform'
                assert doc['spec']['destination']['create'] is True
                assert doc['spec']['destination']['overwrite'] is False
                assert doc['spec']['destination']['type'] == 'Opaque'
                transform = doc['spec']['destination']['transformation']
                assert transform['excludes'] == ['.*']
                assert set(transform['templates']) == {'OPERATOR_DATABASE_URL'}
            elif doc['metadata']['name'] == 'site-evidence-cert-sync':    # 기존 Secret이 없는 새 인증서 (GPU-220)
                assert doc['metadata']['namespace'] == 'monitoring'
                assert doc['spec']['destination']['create'] is True
                assert doc['spec']['destination']['overwrite'] is False
                assert doc['spec']['destination']['type'] == 'Opaque'
            elif doc['metadata']['namespace'] == 'infra-runner' and doc['spec']['destination']['name'] != 'ghcr-pull':  # eks-switch 실행 Job용 새 Secret (GPU-414)
                assert doc['spec']['destination']['name'] in {'eks-runner-aws-identity', 'eks-runner-pfsense'}
                assert doc['spec']['destination']['create'] is True
                assert doc['spec']['destination']['overwrite'] is False
                assert doc['spec']['destination']['type'] == 'Opaque'
                assert doc['spec']['vaultAuthRef'] == doc['metadata']['name']
            elif doc['spec']['destination']['name'] in {f'eks-{a}{suffix}' for a in 'abc' for suffix in ('-kubeconfig', '-relocator-kubeconfig')} | {f'recovery-worker-stop-eks-{a}' for a in 'abc'}:
                assert doc['spec']['destination']['create'] is True
                assert doc['spec']['destination']['overwrite'] is True
            else:
                assert doc['spec']['destination']['create'] is False
            assert doc['spec']['destination']['transformation']['excludeRaw'] is True
            assert not doc['spec'].get('rolloutRestartTargets')
            assert doc['spec']['path'] == f"onprem/{doc['metadata']['namespace']}/{doc['spec']['destination']['name']}"
        assert doc['kind'] not in ['Secret', 'Deployment', 'StatefulSet']
        if doc['kind'] == 'ClusterRole':
            assert doc['rules'] == [{'apiGroups': ['authentication.k8s.io'], 'resources': ['tokenreviews'], 'verbs': ['create']}]
    assert {d['metadata']['name'] for d in docs if d['kind'] == 'VaultDynamicSecret'} == {'backend-db-sync', 'backend-operator-db-sync'}
    backend_app = yaml.safe_load((ROOT / 'bootstrap/onprem/applications/gpu-backend.yaml').read_text())
    assert {'group': 'apps', 'kind': 'Deployment', 'name': 'backend', 'namespace': 'platform',
            'jsonPointers': ['/spec/template/metadata/annotations/vso.secrets.hashicorp.com~1restartedAt']} in backend_app['spec']['ignoreDifferences']
    cloudflare = [doc for doc in docs if doc['kind'] == 'VaultStaticSecret'
                  and doc['metadata']['name'] == 'cloudflare-dns-sync']
    assert len(cloudflare) == 1
    assert cloudflare[0]['metadata']['namespace'] == 'cert-manager'
    issuer = yaml.safe_load((ROOT / 'onprem/platform/cert-manager/issuer/clusterissuer.yaml').read_text())
    token_ref = issuer['spec']['acme']['solvers'][0]['dns01']['cloudflare']['apiTokenSecretRef']
    assert token_ref == {'name': cloudflare[0]['spec']['destination']['name'], 'key': 'api-token'}
    expected = {'eks-a-kubeconfig', 'eks-a-relocator-kubeconfig',
                'eks-b-kubeconfig', 'eks-b-relocator-kubeconfig',
                'eks-c-kubeconfig', 'eks-c-relocator-kubeconfig'}
    worker_secrets = [d for d in docs if d['kind'] == 'VaultStaticSecret'
                      and d['metadata']['namespace'] == 'kueue-system']
    assert {d['spec']['destination']['name'] for d in worker_secrets} == expected
    assert len(worker_secrets) == len(expected)
    for d in worker_secrets:
        name = d['spec']['destination']['name']
        assert d['spec']['vaultAuthRef'] == name + '-sync'
        assert d['spec']['refreshAfter'] == '60s'
    ghcr = [d for d in docs if d['kind'] == 'VaultStaticSecret'
            and d['spec']['destination']['name'] == 'ghcr-pull']
    assert len(ghcr) == 5
    assert {d['metadata']['namespace'] for d in ghcr} == {'platform', 'data-system', 'monitoring', 'staging', 'infra-runner'}
    for d in ghcr:
        assert d['spec']['vaultAuthRef'] == 'ghcr-pull-sync'
        assert 'type' not in d['spec']['destination']  # create:false로 기존 타입 유지
        assert not d['spec']['destination'].get('overwrite', False)
    auths = [d for d in docs if d['kind'] == 'VaultAuth'
             and d['metadata']['name'] == 'ghcr-pull-sync']
    assert len(auths) == 5
    assert {d['metadata']['namespace'] for d in auths} == {'platform', 'data-system', 'monitoring', 'staging', 'infra-runner'}
    for d in auths:
        assert d['spec']['vaultConnectionRef'] == 'vault-vm'
        assert d['spec']['kubernetes']['role'] == d['metadata']['namespace'] + '-ghcr-pull-sync'
    monitoring = [d for d in docs if d.get('metadata', {}).get('namespace') == 'monitoring']
    syncs = [d for d in monitoring if d['kind'] == 'VaultStaticSecret']
    assert {d['spec']['destination']['name'] for d in syncs} == {
        'alertmanager-secrets', 'grafana-secrets', 'postgres-exporter-secrets', 'ghcr-pull',
        'tempo-s3-cert', 'loki-s3-cert', 'mimir-s3-cert', 'site-evidence-cert'}
    assert len(syncs) == 8
    for d in monitoring:
        if d['kind'] == 'VaultAuth':
            assert d['spec']['mount'] == 'monitoring'  # separate API/CA from auth/onprem
            assert d['spec']['kubernetes']['role'] == 'monitoring-' + d['metadata']['name']
    service_accounts = {d['metadata']['name'] for d in monitoring if d['kind'] == 'ServiceAccount'}
    assert service_accounts == {d['spec']['vaultAuthRef'] for d in syncs}
    # 인증서 3종은 클러스터 적용본대로 SA마다 바인딩이 따로 있다 → 같은 ClusterRole을 가리키는 바인딩을 모두 본다.
    subjects = [s for d in docs if d['kind'] == 'ClusterRoleBinding'
                and d['roleRef']['name'] == 'vault-monitoring-tokenreview' for s in d['subjects']]
    assert {s['name'] for s in subjects} == service_accounts
    assert len(subjects) == len(service_accounts)
    assert all(s['namespace'] == 'monitoring' for s in subjects)
    project = yaml.safe_load((ROOT / 'bootstrap/onprem/project-monitoring-vault.yaml').read_text())
    assert {d['name'] for d in project['spec']['destinations']} == {'monitoring'}
    assert {d['namespace'] for d in project['spec']['destinations']} == {
        'monitoring', 'vault-secrets-operator-system'}
    stop_targets = {f'recovery-worker-stop-eks-{worker}' for worker in 'abc'}
    stop_syncs = [d for d in docs if d['kind'] == 'VaultStaticSecret'
                  and d['spec']['destination']['name'] in stop_targets]
    assert {d['spec']['destination']['name'] for d in stop_syncs} == stop_targets
    assert len(stop_syncs) == len(stop_targets)
    for target in stop_syncs:
        spec = target['spec']
        account = spec['destination']['name'] + '-sync'
        assert target['metadata']['namespace'] == 'platform'
        assert spec['vaultAuthRef'] == account and spec['refreshAfter'] == '60s'
        assert 'type' not in spec['destination'] and spec['destination'].get('overwrite') is True
        match = [d for d in docs if d['kind'] == 'VaultAuth' and d['metadata']['name'] == account]
        assert len(match) == 1 and match[0]['metadata']['namespace'] == 'platform'
        assert match[0]['spec'] == {
            'vaultConnectionRef': 'vault-vm', 'method': 'kubernetes', 'mount': 'onprem',
            'kubernetes': {'role': account, 'serviceAccount': account}}
    binding = next(d for d in docs if d['kind'] == 'ClusterRoleBinding'
                   and d['metadata']['name'] == 'vault-recovery-worker-stop-tokenreview')
    assert binding['roleRef']['name'] == 'vault-recovery-worker-stop-tokenreview'
    assert {s['name'] for s in binding['subjects']} == {name + '-sync' for name in stop_targets}
    assert all(s['kind'] == 'ServiceAccount' and s['namespace'] == 'platform' for s in binding['subjects'])
    runner = [d for d in docs if d.get('metadata', {}).get('namespace') == 'infra-runner']
    assert {(d['kind'], d['metadata']['name']) for d in runner if d['kind'] in ('VaultAuth', 'VaultStaticSecret')} == {
        (k, n) for k in ('VaultAuth', 'VaultStaticSecret')
        for n in ('eks-runner-aws-identity-sync', 'eks-runner-pfsense-sync', 'ghcr-pull-sync')}
    for d in runner:
        if d['kind'] == 'VaultAuth' and d['metadata']['name'] != 'ghcr-pull-sync':
            assert d['spec'] == {'vaultConnectionRef': 'vault-vm', 'method': 'kubernetes', 'mount': 'onprem',
                                 'kubernetes': {'role': d['metadata']['name'], 'serviceAccount': d['metadata']['name']}}
    assert count == 63
    apps = [doc for doc in build('bootstrap/onprem/applications')
            if doc['kind'] == 'Application' and doc['metadata']['name'].startswith(
                ('gpu-vault-', 'gpu-monitoring-vault-'))]
    assert len(apps) == 21
    auth_app = next(a for a in apps if a['metadata']['name'] == 'gpu-vault-backend-operator-db')
    assert auth_app['spec']['source']['path'] == 'onprem/platform/vault/backend-operator-db'
    assert auth_app['spec']['source']['targetRevision'] == 'main'
    assert auth_app['spec']['destination'] == {'server': 'https://kubernetes.default.svc', 'namespace': 'platform'}
    runtime = next(d for d in build('onprem/platform/backend/overlays/onprem') if d['kind'] == 'Deployment')
    backend = next(c for c in runtime['spec']['template']['spec']['containers'] if c['name'] == 'backend')
    auth_env = next(e for e in backend['env'] if e['name'] == 'OPERATOR_DATABASE_URL')
    assert auth_env == {'name': 'OPERATOR_DATABASE_URL', 'valueFrom': {'secretKeyRef': {
        'name': 'backend-operator-db', 'key': 'OPERATOR_DATABASE_URL', 'optional': True}}}
    assert not any(e['name'] == 'OPERATOR_ADMIN_DATABASE_URL' for e in backend['env'])
    stop_app = next(a for a in apps if a['metadata']['name'] == 'gpu-vault-recovery-worker-stop')
    assert stop_app['spec']['destination'] == {'server': 'https://kubernetes.default.svc', 'namespace': 'platform'}
    assert stop_app['spec']['source']['targetRevision'] == 'main'
    assert stop_app['spec']['source']['path'] == 'onprem/platform/vault/recovery-worker-stop'
    assert 'FailOnSharedResource=true' in stop_app['spec']['syncPolicy']['syncOptions']
    # 새로 더한 앱은 개수만 맞추지 않고 어디서 무엇을 어디에 올리는지까지 고정한다 (GPU-220)
    cert_app = next(a for a in apps if a['metadata']['name'] == 'gpu-monitoring-vault-site-evidence-cert')
    assert cert_app['spec']['project'] == 'gpu-monitoring-vault'
    assert cert_app['spec']['destination'] == {'name': 'monitoring', 'namespace': 'monitoring'}
    assert cert_app['spec']['source'] == {
        'repoURL': 'https://github.com/DevOops-Team/Gitops.git', 'targetRevision': 'main',
        'path': 'monitoring/onprem/vault/site-evidence-cert'}
    assert {'CreateNamespace=false', 'FailOnSharedResource=true'} <= set(cert_app['spec']['syncPolicy']['syncOptions'])
    for application in apps:
        assert 'automated' not in application['spec'].get('syncPolicy', {})
        assert not application['metadata'].get('finalizers')
        if application['metadata']['name'].startswith('gpu-monitoring-vault-'):
            assert application['spec']['destination']['name'] == 'monitoring'
            assert application['spec']['project'] == 'gpu-monitoring-vault'
    remote_operator = next(a for a in apps if a['metadata']['name'] == 'gpu-monitoring-vault-operator')
    assert remote_operator['spec']['sources'][0]['targetRevision'] == version
    remote_values = yaml.safe_load((ROOT / 'monitoring/onprem/vault/operator/values.yaml').read_text())
    assert remote_values['defaultVaultConnection']['enabled'] is False
    print(f'Vault CRD {count}개 공식 chart {version} schema 검증 및 수동 인계 계약 통과')


if __name__ == '__main__':
    main()
