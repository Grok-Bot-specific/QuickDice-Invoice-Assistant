"""Headless QuickDice adapter. JSON v1 is the primary interface."""
import contextlib
import io
import json
import os
from pathlib import Path
import shlex
import signal
import sys
import time
import click


@click.group(invoke_without_command=True)
@click.option('--json', 'json_mode', is_flag=True, help='Return one JSON v1 response on stdout.')
@click.option('--verbose', is_flag=True, help='Include safe adapter diagnostics; never credentials or raw responses.')
@click.option('--company', type=int, help='Use an existing company without changing GUI selection.')
@click.pass_context
def cli(ctx, json_mode, verbose, company):
    """QuickDice AI PoC. No ERP access. Requires the existing local project."""
    ctx.ensure_object(dict)
    ctx.obj.update(json_mode=json_mode, verbose=verbose, company=company)
    if ctx.invoked_subcommand is None:
        if json_mode or not sys.stdin.isatty():
            return 'status'
        return repl(ctx)


@cli.command('status')
def status():
    """Current company, paths, model and batch summary (read-only)."""
    return 'status'


@cli.group()
def company():
    """Read existing company configuration."""


@company.command('list')
def company_list():
    """List companies; never credentials."""
    return 'company list'


@cli.group()
def invoice():
    """Scan, process and inspect the configured invoice folder."""


@invoice.command('scan')
def invoice_scan():
    """Recursively inventory all PDFs without cloud calls."""
    return 'invoice scan'


@invoice.command('process')
@click.option('--all', 'all_invoices', is_flag=True, required=True,
              help='Authorize the current company folder to its configured AI; costs may apply. Reuses valid caches.')
def invoice_process(all_invoices):
    """Run the SAME A4 service as GUI Start. Requires human-delegated scope authorization.

    Sends uncached PDF pages to the configured Gemini platform. Never calls ERP.
    Ctrl+C pauses after the current request; rerun reuses core results.
    """
    if not all_invoices:
        raise click.UsageError('--all is required')
    return 'invoice process'


@invoice.command('status')
def invoice_status():
    """Per-PDF status, row count, Excel path and warnings."""
    return 'invoice status'


@cli.group()
def errors():
    """Actionable problems and warnings, not raw candidate records."""


@errors.command('list')
def errors_list():
    """Read actual failures and export warnings."""
    return 'errors list'


@cli.group()
def results():
    """Locate saved Excel files without opening Explorer."""


@results.command('path')
def results_path():
    """Return the current company Excel result directory."""
    return 'results path'


def repl(ctx):
    from .utils.repl_skin import ReplSkin
    skin = ReplSkin('quickdice', version='0.1.0', history_file=os.devnull,
                    skill_path=str(Path(__file__).parent / 'skills/SKILL.md'))
    skin.print_banner()
    prompt = skin.create_prompt_session()
    while True:
        try:
            line = skin.get_input(prompt)
            if line.strip().lower() in ('exit', 'quit'):
                break
            if not line.strip():
                continue
            args = shlex.split(line, posix=True)
            if args == ['help']:
                args = ['--help']
            if args[:1] == ['quickdice']:
                args = args[1:]
            if ctx.obj['company'] is not None:
                args = ['--company', str(ctx.obj['company'])] + args
            invoke(args)
        except (EOFError, KeyboardInterrupt):
            break
        except ValueError:
            skin.error('命令引号不完整')
    skin.print_goodbye()
    return None


def invoke(args):
    started = time.perf_counter()
    obj, command, code = {}, 'parse', 0
    response = dict(schema_version='quickdice-cli/v1', success=True, command=command,
                    data={}, warnings=[], errors=[])
    stop = [False]
    previous = signal.getsignal(signal.SIGINT)
    try:
        # Parse errors are also JSON; no raw exception, including in verbose mode.
        command = cli.main(args=args, prog_name='quickdice', standalone_mode=False, obj=obj)
        if not isinstance(command, str):  # Help/REPL has already produced its own output.
            return 0
        response['command'] = command
        signal.signal(signal.SIGINT, lambda *_: stop.__setitem__(0, True))
        # Core stdout is deliberately not forwarded: protocol stays one JSON.
        with contextlib.redirect_stdout(io.StringIO()), contextlib.redirect_stderr(io.StringIO()):
            from .utils.quickdice_backend import Backend
            from .core.service import dispatch
            data = dispatch(Backend(company=obj.get('company')), command, lambda: stop[0])
        response['data'] = data
        incomplete = (command == 'invoice process' and
                      (data['excel_generated'] != data['found'] or data.get('cancelled')))
        bad_scan = command == 'invoice scan' and (data['file_errors'] or not data['complete'])
        if incomplete or bad_scan:
            response.update(success=False, error_code='CANCELLED' if stop[0] else 'BATCH_INCOMPLETE',
                            message='部分文件未完成，请查看逐票状态。', retryable=True)
            code = 130 if stop[0] else 1
        response['warnings'] = [dict(pdf=r['pdf'], messages=r['warnings'])
                                for r in data.get('files', []) if r['warnings']]
        response['errors'] = [dict(pdf=r['pdf'], message=r['error'])
                              for r in data.get('files', []) if r['error']]
    except Exception as exc:
        from .utils.quickdice_backend import Problem
        if isinstance(exc, Problem):
            code = exc.exit_code
            response.update(success=False, error_code=exc.code, message=exc.message, retryable=exc.retryable)
        else:
            code = 2 if isinstance(exc, click.ClickException) else 1
            category = 'USAGE_ERROR' if code == 2 else 'BACKEND_UNAVAILABLE'
            response.update(success=False, error_code=category,
                            message='命令参数无效，请使用 --help。' if code == 2 else '无法完成操作，请检查目录、配置和现有批次状态。',
                            retryable=False)
        response['errors'] = [dict(code=response['error_code'], message=response['message'])]
        if obj.get('verbose'):
            response['diagnostics'] = dict(exception_type=type(exc).__name__)
    finally:
        signal.signal(signal.SIGINT, previous)
    response['elapsed_seconds'] = round(time.perf_counter() - started, 4)
    if '--json' in args or obj.get('json_mode'):
        click.echo(json.dumps(response, ensure_ascii=False, allow_nan=False))
    else:
        click.echo(json.dumps(response, ensure_ascii=False, indent=2, allow_nan=False))
    return code


def main():
    if hasattr(sys.stdout, 'reconfigure'):
        sys.stdout.reconfigure(encoding='utf8')
        sys.stderr.reconfigure(encoding='utf8')
    raise SystemExit(invoke(sys.argv[1:]))


if __name__ == '__main__':
    main()
