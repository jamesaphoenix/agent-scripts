#!/usr/bin/env python3
"""Email a short host alert for a failed systemd unit. No logs or secret values in the mail.

The recipient comes from JUD_ALERT_RECIPIENT (set in /etc/jud/host-alert.env). The mail goes out
through Resend from host-alerts@provenagents.dev. The key is read with `op` using the service-account
token the staging backup tooling already installs in /etc/jud/staging-backups-service.env (one read
per alert)."""
import datetime
import hashlib
import json
import os
import re
import socket
import subprocess
import sys
import urllib.error
import urllib.request

# Internal infra mail goes out from provenagents.dev, never from a product domain.
KEY_REF = 'op://api-keys/Resend/api_key'
SENDER = 'Host alerts <host-alerts@provenagents.dev>'
HINTS = {
    'jud-disk-check.service': 'Disk space is critical. Run `docker system df` and `df -h /`, then see agent-loops/a-series-hosting/README.md (Disk full).',
    'jud-host-cleanup.service': 'The daily Docker hygiene job failed.',
    'jud-stack-check.service': 'An expected stack or container is down or unhealthy on two consecutive checks. The journal names the stack and check. See agent-loops/a-series-hosting/README.md (After a reboot).',
    'jud-image-retention.service': 'Release and image retention failed, so old releases are not being pruned.',
    'jud-ups-check.service': 'The UPS shutdown chain is broken on two consecutive checks (driver, upsd, upsmon, a secondary not connected, or a leftover dry-run flag). A power cut may not shut the machines down cleanly. Run `sudo python3 /opt/jud-ci/agent-loops/ups-nut/primary/ups-check.py --report`; see agent-loops/ups-nut/README.md.',
    'jud-ups-resume.service': 'After a UPS shutdown, some containers could not be started again. Run `sudo python3 /opt/jud-ci/agent-loops/ups-nut/primary/stacks.py resume`; see agent-loops/ups-nut/README.md.',
}


def payload(unit, host, day, recipient):
    if len(unit) > 180 or not re.fullmatch(r'[A-Za-z0-9.@_:-]+', unit):
        raise ValueError('Invalid unit name')
    if not re.fullmatch(r'[A-Za-z0-9.-]{1,80}', host):
        raise ValueError('Invalid host name')
    if not re.fullmatch(r'[^@\s,;]{1,64}@[A-Za-z0-9.-]{3,190}', recipient):
        raise ValueError('JUD_ALERT_RECIPIENT is not set to one address')
    key = 'host-alert-' + hashlib.sha256('/'.join((host, unit, day)).encode()).hexdigest()
    hint = HINTS.get(unit, 'A scheduled host job failed.')
    text = '%s\n\nHost: %s\nUnit: %s\nUTC date: %s\n\nInspect with: journalctl -u %s -n 80\n' % (hint, host, unit, day, unit)
    return key, {'to': [recipient], 'subject': '[%s] %s needs attention' % (host, unit), 'text': text}


def read(reference):
    result = subprocess.run(['op', 'read', reference], capture_output=True, text=True, timeout=30)
    if result.returncode:
        raise RuntimeError('Cannot read alert credential')
    return result.stdout.strip()


def send(unit, host, day, recipient, sender, token, *, opener=urllib.request.urlopen):
    key, body = payload(unit, host, day, recipient)
    body['from'] = sender
    request = urllib.request.Request(
        'https://api.resend.com/emails', data=json.dumps(body).encode(), method='POST',
        headers={'Authorization': 'Bearer ' + token, 'Content-Type': 'application/json', 'Idempotency-Key': key,
                 'User-Agent': 'host-alerts/1.0', 'Accept': 'application/json'})
    try:
        with opener(request, timeout=30) as response:
            result = json.load(response)
    except urllib.error.HTTPError as error:
        status = error.code
        error.close()
        raise RuntimeError('Host alert failed: http_status=%d' % status) from None
    except (urllib.error.URLError, ValueError):
        raise RuntimeError('Host alert failed: transport or response error') from None
    if not isinstance(result, dict) or not isinstance(result.get('id'), str):
        raise RuntimeError('Host alert failed: missing provider acknowledgement')
    return {'status': 'accepted', 'provider_id': result['id']}


def main():
    day = datetime.datetime.now(datetime.timezone.utc).date().isoformat()
    recipient = os.environ.get('JUD_ALERT_RECIPIENT', '')
    payload(sys.argv[1], socket.gethostname(), day, recipient)   # validate before spending op reads
    print(json.dumps(send(sys.argv[1], socket.gethostname(), day, recipient, SENDER, read(KEY_REF))))


if __name__ == '__main__':
    try:
        main()
    except (RuntimeError, ValueError, IndexError) as error:
        print(str(error), file=sys.stderr)
        sys.exit(1)
