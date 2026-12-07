#!/usr/bin/env python3
"""Emails the power events jud-ups-event queued in /var/lib/jud-ups/events/pending (on battery,
back on mains, forced shutdown, battery replacement, lost UPS communication).

Started by jud-ups-notify.path whenever `pending` exists. Waits a few seconds so a short cut
(on battery, then back on mains) arrives as one mail, takes the queue atomically and sends one
mail through Resend from ups-monitor@provenagents.dev (internal infra mail never uses a product
domain) to the host alert recipient. One `op` read per mail, with the service-account token the
host alerts already use. Best effort by design: during an outage the internet is often down too, and the
shutdown never waits for this."""
import hashlib
import json
import os
import socket
import subprocess
import sys
import time
import urllib.error
import urllib.request
from pathlib import Path

EVENTS = Path('/var/lib/jud-ups/events')
KEY_REF = 'op://api-keys/Resend/api_key'
SENDER = 'UPS monitor <ups-monitor@provenagents.dev>'
SETTLE_SECONDS = 20


def compose(lines, host):
    """(idempotency key, subject, text) for the queued event lines `stamp<TAB>event<TAB>message`."""
    rows = [line.split('\t', 2) for line in lines if line.count('\t') >= 2]
    if not rows:
        raise ValueError('no events queued')
    subject = '[%s] UPS: %s' % (host, rows[-1][2][:120])
    text = 'Power events on the Eaton UPS (times in UTC):\n\n' + '\n'.join(
        '%s  %s' % (stamp, message) for stamp, _, message in rows)
    text += '\n\nInspect with: upsc eaton@localhost; journalctl -t jud-ups-event -t jud-ups-shutdown -n 50\n'
    key = 'ups-' + hashlib.sha256('\n'.join(lines).encode()).hexdigest()
    return key, subject, text


def main():
    pending = EVENTS / 'pending'
    if not pending.exists():
        return 0
    time.sleep(SETTLE_SECONDS)
    sending = EVENTS / 'sending'
    os.replace(pending, sending)
    lines = sending.read_text().splitlines()
    sending.unlink()
    key, subject, text = compose(lines, socket.gethostname())
    recipient = os.environ.get('JUD_ALERT_RECIPIENT', '')
    if '@' not in recipient:
        raise RuntimeError('JUD_ALERT_RECIPIENT is not set')
    key_read = subprocess.run(['op', 'read', KEY_REF], capture_output=True, text=True, timeout=30)
    if key_read.returncode or not key_read.stdout.strip():
        raise RuntimeError('Cannot read the mail credential')
    body = {'from': SENDER, 'to': [recipient], 'subject': subject, 'text': text}
    request = urllib.request.Request(
        'https://api.resend.com/emails', data=json.dumps(body).encode(), method='POST',
        headers={'Authorization': 'Bearer ' + key_read.stdout.strip(), 'Content-Type': 'application/json',
                 'Idempotency-Key': key, 'User-Agent': 'host-alerts/1.0', 'Accept': 'application/json'})
    try:
        with urllib.request.urlopen(request, timeout=30) as response:
            print(json.dumps({'status': 'accepted', 'provider_id': json.load(response).get('id')}))
    except urllib.error.HTTPError as error:
        raise RuntimeError('UPS mail failed: http_status=%d' % error.code) from None
    except (urllib.error.URLError, ValueError):
        raise RuntimeError('UPS mail failed: transport or response error') from None
    return 0


if __name__ == '__main__':
    try:
        sys.exit(main())
    except (RuntimeError, ValueError, OSError, subprocess.TimeoutExpired) as error:
        print(str(error), file=sys.stderr)
        sys.exit(1)
