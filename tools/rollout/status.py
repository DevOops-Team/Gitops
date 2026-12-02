#!/usr/bin/env python3
"""Read-only deployment completion checks. JSON output contains no Secret data."""
import argparse
from datetime import datetime, timezone
import json
import subprocess
import sys


def assess(deployment, application, slices):
    failures = []
    desired = deployment.get('spec', {}).get('replicas', 1)
    state = deployment.get('status', {})
    generation = deployment.get('metadata', {}).get('generation')
    if not generation or state.get('observedGeneration', 0) < generation:
        failures.append('Deployment status has not observed the current generation')
    if desired <= 0:
        failures.append('Deployment is scaled to zero')
    for key in ('replicas', 'updatedReplicas', 'readyReplicas', 'availableReplicas'):
        if state.get(key, 0) != desired:
            failures.append(f'{key}={state.get(key, 0)}, expected {desired}')
    for condition in state.get('conditions', []):
        if condition.get('type') == 'Progressing' and condition.get('reason') == 'ProgressDeadlineExceeded':
            failures.append('Deployment exceeded its progress deadline')
    argo = application.get('status', {})
    for key, expected in (('sync', 'Synced'), ('health', 'Healthy')):
        if argo.get(key, {}).get('status') != expected:
            failures.append(f'Argo {key} is not {expected}')
    addresses = set()
    for item in (slices or {}).get('items', []):
        for endpoint in item.get('endpoints', []):
            condition = endpoint.get('conditions', {})
            if condition.get('ready') is True and not condition.get('terminating', False):
                addresses.update(endpoint.get('addresses', []))
    if slices is not None and len(addresses) < desired:
        failures.append(f'ready endpoint addresses={len(addresses)}, expected at least {desired}')
    return failures


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--namespace', default='platform')
    parser.add_argument('--deployment', required=True)
    parser.add_argument('--application', required=True)
    parser.add_argument('--service', help='Check EndpointSlices when the app exposes a Service')
    parser.add_argument('--context', help='Explicit kubectl context')
    args = parser.parse_args()
    command = ['kubectl']
    if args.context:
        command += ['--context', args.context]

    def get(namespace, *resource):
        return json.loads(subprocess.check_output(
            command + ['--request-timeout=15s', '-n', namespace, 'get', *resource, '-o', 'json'], text=True))

    report = {'checked_at': datetime.now(timezone.utc).isoformat(),
              'namespace': args.namespace, 'deployment_name': args.deployment,
              'service_name': args.service, 'application_name': args.application}
    try:
        deployment = get(args.namespace, 'deployment', args.deployment)
        application = get('argocd', 'application', args.application)
        slices = (get(args.namespace, 'endpointslices', '-l', 'kubernetes.io/service-name=' + args.service)
                  if args.service else None)
        report.update(deployment=deployment, application=application, endpoint_slices=slices)
        report['failures'] = assess(deployment, application, slices)
    except (subprocess.CalledProcessError, json.JSONDecodeError, OSError) as error:
        report['failures'] = [f'Collection failed: {error}']
    # Output metadata/status evidence only. Deployment env may contain operational configuration.
    if 'deployment' in report:
        report['deployment'] = {key: deployment.get(key) for key in ('metadata', 'status')}
        report['images'] = [c['image'] for c in deployment['spec']['template']['spec']['containers']]
        report['application'] = {'status': application.get('status', {})}
    print(json.dumps(report, indent=2))
    return 1 if report['failures'] else 0


if __name__ == '__main__':
    sys.exit(main())
