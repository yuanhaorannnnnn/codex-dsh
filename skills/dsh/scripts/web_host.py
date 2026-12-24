"""Control delegations through the DSH Web Host's local Unix socket."""

import argparse
import hashlib
import json
import os
from pathlib import Path
import re
import socket
import sqlite3
import sys
from contextlib import closing

from delegations import Delegations

REVIEW_LIMIT = 128 * 1024


class HostRejected(ValueError):
    pass


def rpc(path, action, **fields):
    with socket.socket(socket.AF_UNIX, socket.SOCK_STREAM) as client:
        client.settimeout(12)
        client.connect(str(path))
        client.sendall(json.dumps(dict(action=action, **fields)).encode() + b'\n')
        with client.makefile('rb') as stream:
            reply = json.loads(stream.readline(1024 * 1024))
    if not reply['ok']:
        raise HostRejected(reply['error'])
    return reply['value']


def resolve_owner(env=None):
    """Derive a trusted caller session key from harness-injected environment variables.

    Preserves bare CODEX_THREAD_ID for backward compatibility with existing Codex records,
    and namespaces Antigravity (`antigravity:<id>`) and DSH (`dsh:<id>`) callers.
    """
    env = os.environ if env is None else env
    dsh_sid = (env.get('DSH_SESSION_ID') or '').strip()
    anti_cid = (env.get('ANTIGRAVITY_CONVERSATION_ID') or '').strip()
    codex_tid = (env.get('CODEX_THREAD_ID') or '').strip()
    if env.get('DSH_SHELL') == '1' and dsh_sid:
        return f'dsh:{dsh_sid}'
    if env.get('ANTIGRAVITY_AGENT') == '1' and anti_cid:
        return f'antigravity:{anti_cid}'
    if codex_tid:
        return codex_tid
    if anti_cid:
        return f'antigravity:{anti_cid}'
    if dsh_sid:
        return f'dsh:{dsh_sid}'
    return None


def run(args, owner, state_dir, prompt):
    runtime = Path('/run/user') / str(os.getuid()) / 'codex-dsh'
    endpoint = Path(os.environ.get('CODEX_DSH_SOCKET') or runtime / 'web.sock')
    if args.action in ('probe', 'models'):
        return rpc(endpoint, args.action)
    if not owner:
        raise ValueError('Caller session ID is missing (expected CODEX_THREAD_ID, ANTIGRAVITY_CONVERSATION_ID, or DSH_SESSION_ID)')
    if args.action in ('start', 'send'):
        if not prompt.strip() or len(prompt.encode()) > REVIEW_LIMIT:
            raise ValueError('Expected nonempty UTF-8 prompt within the Host limit')
        if not re.fullmatch(r'[a-zA-Z0-9_-]{16,100}', args.request):
            raise ValueError('A stable request ID is required')

    def require_attach():
        if rpc(endpoint, 'probe').get('attach_enabled') is not True:
            raise ValueError('This DSH Web Host does not yet support existing sessions')

    def route(task):
        if task.review:
            if rpc(endpoint, 'probe').get('review_enabled') is not True:
                raise ValueError('This DSH Web Host does not support scoped reviews')
            return dict(task=task.task_id, cwd=task.workspace, preset=task.preset, review=task.review)
        if task.attached:
            require_attach()
            return dict(task=task.task_id, session_id=task.session_id,
                        cwd=task.workspace, preset=task.preset)
        return dict(task=task.task_id)

    def request_key(task, request):
        if task.review and request == task.request_id:
            return 'start-' + task.task_id
        digest = hashlib.sha256(request.encode()).hexdigest()
        return f'send-{task.task_id}-{digest}' if task.attached or task.review else 'send-' + digest

    state_dir.mkdir(mode=0o700, parents=True, exist_ok=True)
    with closing(sqlite3.connect(state_dir / 'web-delegations.sqlite')) as conn:
        delegations = Delegations(conn)
        accepted = False
        if args.action == 'start':
            target = getattr(args, 'session', None)
            model = getattr(args, 'review_model', None)
            effort = getattr(args, 'effort', None)
            review = None
            if model:
                if target is not None or not args.cwd or args.preset not in (None, 'read-only'):
                    raise ValueError('Review requires a new session, explicit workspace, and read-only permission')
                if rpc(endpoint, 'probe').get('review_enabled') is not True:
                    raise ValueError('This DSH Web Host does not support scoped reviews')
                review = dict(zip(('provider', 'model'), model))
                if effort is not None:
                    review['reasoningEffort'] = effort
            elif effort is not None:
                raise ValueError('Reasoning effort requires an exact review model')
            if review is None and len(prompt.encode()) > 16000:
                raise ValueError('Delegation prompt exceeds 16000 bytes')
            cwd = str(Path(args.cwd).resolve(strict=True)) if args.cwd else None
            if cwd and not Path(cwd).is_dir():
                raise ValueError('Workspace is not a directory')
            identity = hashlib.sha256((args.request + '\0' + prompt).encode()).hexdigest()
            if target is not None:
                if not target.strip():
                    raise ValueError('Expected a DSH session ID')
                if owner.startswith('dsh:') and target.strip() == owner.removeprefix('dsh:'):
                    raise ValueError('Refusing to attach a DSH delegation to the calling DSH session')
                require_attach()
                # attach only resolves the destination. No message or record on a miss.
                expect = {key: value for key, value in (('cwd', cwd), ('preset', args.preset))
                          if value is not None}
                selected = rpc(endpoint, 'attach', session_id=target, **expect)
                if selected['session_id'] != target or (cwd and selected['workspace'] != cwd):
                    raise ValueError('DSH did not confirm the requested session and workspace')
                if args.preset and selected['preset'] != args.preset:
                    raise ValueError('DSH permission preset differs from the requested scope')
                cwd, preset = selected['workspace'], selected['preset']
            else:
                cwd = cwd or str(Path.cwd())
                preset = 'read-only' if review else args.preset or 'danger-full-access'
            task, first = delegations.begin(
                owner, args.request, cwd, preset, identity, target,
                preset_is_default=target is None and args.preset is None and review is None,
                review=review,
            )
            if not first and not task.session_id:
                return dict(task_id=task.task_id, status='submission_unknown')
            if first:
                fields = dict(task=task.task_id, cwd=cwd, preset=preset)
                if review:
                    fields['review'] = review
                sending = False
                try:
                    if target is None:
                        created = rpc(endpoint, 'create', **fields)
                        delegations.bind(owner, task.task_id, created['session_id'])
                        task = delegations.get(owner, task.task_id)
                    else:
                        fields['session_id'] = target
                    sending = True
                    receipt = rpc(endpoint, 'send', request='start-' + task.task_id, text=prompt, **fields)
                    if receipt.get('accepted') is not True or receipt.get('session_id') != task.session_id:
                        raise ValueError('No matching submission receipt from DSH')
                    accepted = True
                except (ValueError, OSError) as error:
                    blocked = review and not sending and isinstance(error, HostRejected)
                    return dict(task_id=task.task_id, session_id=task.session_id,
                                status='blocked' if blocked else 'submission_unknown', error=str(error))
        else:
            initial_request = getattr(args, 'initial_request', None)
            task = delegations.by_request(owner, initial_request) if initial_request else delegations.get(owner, args.task)
            if not task.session_id:
                return dict(task_id=task.task_id, status='submission_unknown')
            if args.action == 'send':
                if task.review is None and len(prompt.encode()) > 16000:
                    raise ValueError('Delegation prompt exceeds 16000 bytes')
                if task.review and args.request == task.request_id:
                    raise ValueError('Use a new request ID for a review follow-up')
                key = request_key(task, args.request)
                fields = dict(route(task), cwd=task.workspace, preset=task.preset)
                result = rpc(endpoint, 'send', request=key, text=prompt, **fields)
                return dict(task_id=task.task_id, **result)
            if args.action == 'stop':
                result = rpc(endpoint, 'stop', **route(task))
                return dict(task_id=task.task_id, **result)
    try:
        fields = route(task)
        if task.review:
            request = getattr(args, 'request', None) or task.request_id
            if not re.fullmatch(r'[a-zA-Z0-9_-]{16,100}', request):
                raise ValueError('A valid review request ID is required')
            fields['request'] = request_key(task, request)
        result = rpc(endpoint, 'status', **fields)
    except (OSError, ValueError) as error:
        result = dict(status='status_unavailable', session_id=task.session_id, error=str(error))
    if accepted:
        result['accepted'] = True
    return dict(task_id=task.task_id, workspace=task.workspace, preset=task.preset, **result)


def main():
    parser = argparse.ArgumentParser()
    actions = parser.add_subparsers(dest='action', required=True)
    actions.add_parser('probe')
    actions.add_parser('models')
    start = actions.add_parser('start')
    start.add_argument('--session', help='Existing DSH session ID. Omit to start a new conversation.')
    start.add_argument('--cwd', help='New session workspace or an expected workspace for an existing session.')
    start.add_argument('--preset', choices=('read-only', 'workspace-write', 'danger-full-access'),
                       help='New sessions default to full access; for existing sessions, '
                            'this checks the selected preset.')
    start.add_argument('--request', required=True)
    start.add_argument('--review-model', nargs=2, metavar=('PROVIDER', 'MODEL'))
    start.add_argument('--effort')
    for command in ('status', 'send', 'stop'):
        action = actions.add_parser(command)
        if command == 'send':
            action.add_argument('--request', required=True)
        if command == 'status':
            target = action.add_mutually_exclusive_group(required=True)
            target.add_argument('--task')
            target.add_argument('--initial-request', help='Recover a task by its initial request ID.')
            action.add_argument('--request', help='Review turn request ID, defaults to the initial request.')
        else:
            action.add_argument('--task', required=True)
    args = parser.parse_args()
    try:
        prompt = sys.stdin.buffer.read(REVIEW_LIMIT + 1).decode('utf-8') if args.action in ('start', 'send') else ''
        result = run(args, resolve_owner(), Path.home() / '.local/state/codex-dsh', prompt)
        print(json.dumps(result, ensure_ascii=False))
    except (ValueError, LookupError, OSError, sqlite3.Error) as error:
        print(f'DSH Web error: {error}', file=sys.stderr)
        return 1
    return 0


if __name__ == '__main__':
    sys.exit(main())
