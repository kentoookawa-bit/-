#!/usr/bin/env python3
"""
STGアップロード コマンド自動実行ツール

教科書「最新化業務：STGアップロード」の
コマンドプロンプト手順を自動化します。

使い方:
  python stg_upload.py              # 対話モードで実行
  python stg_upload.py --dry-run    # コマンド確認のみ（実行しない）
  python stg_upload.py --step       # ステップ確認しながら実行
"""

import sys
import os
import time
import click
import yaml
import pyotp
import pexpect
from rich.console import Console
from rich.panel import Panel
from rich.table import Table
from rich.prompt import Prompt, Confirm
from rich.progress import Progress, SpinnerColumn, TextColumn
from rich import print as rprint
from rich.rule import Rule
from rich.text import Text

console = Console()

# ======================================================================
# 定数
# ======================================================================

# ECS接続コマンドのテンプレート
ECS_COMMAND_TEMPLATE = (
    "ECS_ENV={env} "
    "CLUSTER_NAME=kpiee-$ECS_ENV "
    "SERVICE_NAME=kpiee-$ECS_ENV-ecs-exec "
    "CONTAINER_NAME=kpiee-$ECS_ENV-rails "
    "TASK_ARN=$(aws ecs list-tasks --cluster $CLUSTER_NAME "
    "--service-name $SERVICE_NAME --output text --query 'taskArns[0]') "
    "aws ecs execute-command "
    "--cluster $CLUSTER_NAME "
    "--task $TASK_ARN "
    "--container $CONTAINER_NAME "
    "--command \"/bin/bash\" "
    "--interactive"
)

# プロンプトパターン（pexpect用）
PROMPT_BASTION    = r"\[daf-ts-.*@kpiee-infra-dev ~\]\$"
PROMPT_EC2        = r"\[ec2-user@kpiee-infra-dev ~\]\$"
PROMPT_CONTAINER  = r"root@ip-[\d-]+:/app#"
PROMPT_TOTP       = r"[Vv]erification code"
PROMPT_SSH_KEY    = r"Are you sure you want to continue connecting"

# ======================================================================
# 設定読み込み
# ======================================================================

def load_config(config_path: str) -> dict:
    """設定ファイルを読み込む"""
    if not os.path.exists(config_path):
        console.print(f"[red]エラー: 設定ファイルが見つかりません: {config_path}[/red]")
        console.print("[yellow]config.yaml.example をコピーして config.yaml を作成してください[/yellow]")
        sys.exit(1)

    with open(config_path, "r", encoding="utf-8") as f:
        return yaml.safe_load(f)


def validate_config(config: dict):
    """設定値の必須チェック"""
    errors = []

    ssh = config.get("ssh", {})
    if not ssh.get("bastion_host"):
        errors.append("ssh.bastion_host が未設定です")

    aws = config.get("aws", {})
    if not aws.get("env"):
        errors.append("aws.env が未設定です")

    commands = config.get("import_commands", [])
    if not commands:
        errors.append("import_commands が空です")
    else:
        for i, cmd in enumerate(commands):
            if not cmd.get("command") or cmd["command"].endswith("_HERE"):
                errors.append(f"import_commands[{i}] ({cmd.get('name', '?')}) のコマンドが未設定です")

    if errors:
        console.print("[red bold]設定エラー:[/red bold]")
        for e in errors:
            console.print(f"  [red]• {e}[/red]")
        console.print("\n[yellow]config.yaml を確認してください[/yellow]")
        sys.exit(1)


# ======================================================================
# 表示ヘルパー
# ======================================================================

def print_header():
    """ヘッダーを表示"""
    console.print()
    console.print(Panel.fit(
        "[bold cyan]STGアップロード コマンド自動実行ツール[/bold cyan]\n"
        "[dim]最新化業務 ▶ STGアップロード 手順③〜④ 自動化[/dim]",
        border_style="cyan"
    ))
    console.print()


def print_step(step_num: int, title: str, total: int = None):
    """ステップ見出しを表示"""
    label = f"STEP {step_num}" + (f"/{total}" if total else "")
    console.print(Rule(f"[bold green]{label}[/bold green]  {title}"))


def print_command_box(cmd: str, label: str = "コマンド"):
    """コマンドをボックス表示"""
    console.print(Panel(
        f"[bold yellow]{cmd}[/bold yellow]",
        title=f"[dim]{label}[/dim]",
        border_style="yellow"
    ))


def print_success(msg: str):
    console.print(f"[bold green]✔[/bold green] {msg}")


def print_info(msg: str):
    console.print(f"[cyan]ℹ[/cyan] {msg}")


def print_warn(msg: str):
    console.print(f"[yellow]⚠[/yellow]  {msg}")


def print_error(msg: str):
    console.print(f"[bold red]✘[/bold red] {msg}")


def show_totp(secret: str) -> str:
    """TOTPコードを生成・表示する"""
    totp = pyotp.TOTP(secret)
    code = totp.now()
    remaining = 30 - (int(time.time()) % 30)
    console.print(
        f"[bold magenta]Google Authenticator コード: {code}[/bold magenta]  "
        f"[dim](残り {remaining}秒)[/dim]"
    )
    return code


# ======================================================================
# ドライランモード：コマンドを表示するだけ
# ======================================================================

def run_dry_run(config: dict):
    """コマンドを実行せず、全手順を表示する"""
    ssh = config["ssh"]
    aws = config["aws"]
    commands = config["import_commands"]
    total_steps = 4 + len(commands)

    console.print("[bold yellow]【ドライランモード】コマンドの確認のみ行います[/bold yellow]\n")

    # STEP 1
    print_step(1, "Amazon Linux 2 AMI へログイン", total_steps)
    jump_cmd = ssh.get("jump_command", "")
    if jump_cmd:
        print_command_box(jump_cmd, "①踏み台へ接続（任意）")
    else:
        print_info("jump_command が未設定のため、このステップはスキップされます")
    console.print()

    # STEP 2
    print_step(2, "踏み台サーバーへ接続", total_steps)
    print_command_box(f"ssh {ssh['bastion_host']}", "②踏み台SSH接続")
    if ssh.get("totp_secret"):
        print_info("Verification code は自動生成されます（Google Authenticator）")
    else:
        print_info("Verification code は手動入力が必要です")
    console.print()

    # STEP 3
    print_step(3, "EC2ユーザーへ切替え", total_steps)
    print_command_box("sudo su - ec2-user", "③ユーザー切替え")
    console.print()

    # STEP 4
    print_step(4, "ECSコンテナへ接続", total_steps)
    ecs_cmd = ECS_COMMAND_TEMPLATE.format(env=aws["env"])
    print_command_box(ecs_cmd, "④ECS execute-command")
    console.print()

    # STEP 5〜N: 取り込みコマンド
    for i, cmd_conf in enumerate(commands, start=5):
        print_step(i, f"取り込みコマンド実行: {cmd_conf['name']}", total_steps)
        print_command_box(cmd_conf["command"], cmd_conf["name"])
        timeout = cmd_conf.get("timeout", 60)
        print_info(f"タイムアウト: {timeout}秒")
        console.print()

    console.print(Panel(
        "[bold green]ドライランが完了しました。[/bold green]\n"
        "実際に実行する場合は --dry-run オプションなしで起動してください",
        border_style="green"
    ))


# ======================================================================
# ステップ確認モード
# ======================================================================

def run_step_mode(config: dict):
    """各コマンドを表示しながら、確認を取りつつ実行ガイドする"""
    ssh = config["ssh"]
    aws = config["aws"]
    commands = config["import_commands"]

    console.print("[bold cyan]【ステップ確認モード】[/bold cyan] 各手順を確認しながら進めます\n")

    # STEP 1: Amazon Linux 2 AMI
    print_step(1, "Amazon Linux 2 AMI へログイン（任意）")
    jump_cmd = ssh.get("jump_command", "")
    if jump_cmd:
        print_command_box(jump_cmd)
        print_info("このコマンドが不要な場合はスキップしてください")
        Confirm.ask("  STEP 1 完了しましたか？", default=True)
    else:
        print_info("jump_command が未設定のためスキップします")
    console.print()

    # STEP 2: 踏み台 SSH
    print_step(2, "踏み台サーバーへ接続")
    print_command_box(f"ssh {ssh['bastion_host']}")

    if ssh.get("totp_secret"):
        console.print("[dim]Verification code を聞かれたら下記コードを入力してください:[/dim]")
        show_totp(ssh["totp_secret"])
    else:
        print_warn("totp_secret が未設定です。Google Authenticator アプリで確認してください")

    Confirm.ask("  STEP 2 完了しましたか？", default=True)
    console.print()

    # STEP 3: EC2ユーザー切替え
    print_step(3, "EC2ユーザーへ切替え")
    print_command_box("sudo su - ec2-user")
    print_info("[ec2-user@kpiee-infra-dev ~]$ に切り替わればOKです")
    Confirm.ask("  STEP 3 完了しましたか？", default=True)
    console.print()

    # STEP 4: ECS接続
    print_step(4, "ECSコンテナへ接続")
    ecs_cmd = ECS_COMMAND_TEMPLATE.format(env=aws["env"])
    print_command_box(ecs_cmd)
    print_info("root@ip-10-1-1-XX:/app# に切り替わればOKです")
    Confirm.ask("  STEP 4 完了しましたか？", default=True)
    console.print()

    # STEP 5〜N: 取り込みコマンド
    for i, cmd_conf in enumerate(commands, start=5):
        print_step(i, f"取り込みコマンド: {cmd_conf['name']}")
        print_command_box(cmd_conf["command"], cmd_conf["name"])
        timeout = cmd_conf.get("timeout", 60)
        if timeout >= 120:
            print_warn(f"このコマンドは完了まで時間がかかります（タイムアウト目安: {timeout}秒）")
        print_info("root@ip-10-1-1-XX:/app# が出たら次のコマンドへ進んでください")
        Confirm.ask(f"  {cmd_conf['name']} 完了しましたか？", default=True)
        console.print()

    _show_completion_message()


# ======================================================================
# 自動実行モード（pexpect）
# ======================================================================

def run_auto_mode(config: dict):
    """pexpect を使って接続からコマンド実行まで自動化する"""
    ssh = config["ssh"]
    aws = config["aws"]
    commands = config["import_commands"]

    console.print("[bold cyan]【自動実行モード】[/bold cyan] 接続からコマンド実行まで自動で行います\n")
    console.print("[yellow]⚠ MFA入力が必要な場合はプロンプトに従って入力してください[/yellow]\n")

    child = None

    try:
        # --- STEP 1: Amazon Linux 2 AMI 接続（任意） ---
        jump_cmd = ssh.get("jump_command", "")
        if jump_cmd:
            print_step(1, "Amazon Linux 2 AMI へ接続")
            print_command_box(jump_cmd)
            child = _spawn(jump_cmd)
            _wait_for_prompt(child, [PROMPT_BASTION, r"\$", r"#"], "AMI接続")
            print_success("AMI接続完了")
        else:
            print_step(1, "踏み台サーバーへ直接接続（AMIスキップ）")
            child = _spawn(f"ssh {ssh['bastion_host']}")

        # --- STEP 2: 踏み台サーバー接続 ---
        if jump_cmd:
            print_step(2, "踏み台サーバーへ接続")
            child.sendline(f"ssh {ssh['bastion_host']}")

        _handle_ssh_key_check(child)

        # TOTP 入力
        idx = child.expect([PROMPT_TOTP, PROMPT_BASTION], timeout=30)
        if idx == 0:
            _input_totp(child, ssh.get("totp_secret", ""))
            _wait_for_prompt(child, [PROMPT_BASTION], "踏み台接続")

        print_success(f"{ssh['bastion_host']} 接続完了")
        console.print()

        # --- STEP 3: ec2-user に切替え ---
        print_step(3, "EC2ユーザーへ切替え")
        print_command_box("sudo su - ec2-user")
        child.sendline("sudo su - ec2-user")
        _wait_for_prompt(child, [PROMPT_EC2], "ec2-user切替え")
        print_success("ec2-user 切替え完了")
        console.print()

        # --- STEP 4: ECS接続 ---
        print_step(4, "ECSコンテナへ接続")
        ecs_cmd = ECS_COMMAND_TEMPLATE.format(env=aws["env"])
        print_command_box(ecs_cmd)
        child.sendline(ecs_cmd)
        _wait_for_prompt(child, [PROMPT_CONTAINER], "ECS接続", timeout=120)
        print_success("コンテナ接続完了（root@ip-XX:/app#）")
        console.print()

        # --- STEP 5〜N: 取り込みコマンド ---
        for i, cmd_conf in enumerate(commands, start=5):
            print_step(i, f"取り込みコマンド: {cmd_conf['name']}")
            print_command_box(cmd_conf["command"], cmd_conf["name"])
            timeout = cmd_conf.get("timeout", 60)

            if timeout >= 120:
                print_warn(f"完了まで時間がかかります... (最大 {timeout}秒)")

            child.sendline(cmd_conf["command"])
            _wait_for_prompt(child, [PROMPT_CONTAINER], cmd_conf["name"], timeout=timeout)
            print_success(f"{cmd_conf['name']} 完了")
            console.print()

        _show_completion_message()

    except pexpect.EOF:
        print_error("接続が予期せず切断されました")
        sys.exit(1)
    except pexpect.TIMEOUT as e:
        print_error(f"タイムアウトしました: {e}")
        if child:
            console.print(f"[dim]最後の出力:\n{child.before}[/dim]")
        sys.exit(1)
    except KeyboardInterrupt:
        console.print("\n[yellow]ユーザーによって中断されました[/yellow]")
        sys.exit(0)
    finally:
        if child and child.isalive():
            child.close()


# ======================================================================
# pexpect ヘルパー関数
# ======================================================================

def _spawn(cmd: str) -> pexpect.spawn:
    """コマンドをspawnする"""
    print_info(f"実行: {cmd}")
    child = pexpect.spawn(cmd, encoding="utf-8", timeout=30)
    child.logfile_read = sys.stdout  # デバッグ用（進捗確認）
    return child


def _handle_ssh_key_check(child: pexpect.spawn):
    """SSH ホストキー確認の自動応答"""
    idx = child.expect([PROMPT_SSH_KEY, PROMPT_TOTP, PROMPT_BASTION, PROMPT_EC2], timeout=15)
    if idx == 0:
        child.sendline("yes")
        print_info("SSH ホストキーを承認しました")


def _wait_for_prompt(
    child: pexpect.spawn,
    patterns: list,
    label: str,
    timeout: int = 60
):
    """指定プロンプトが出るまで待機する"""
    with Progress(
        SpinnerColumn(),
        TextColumn(f"[cyan]{label} 処理中...[/cyan]"),
        console=console,
        transient=True,
    ) as progress:
        progress.add_task("", total=None)
        child.expect(patterns, timeout=timeout)


def _input_totp(child: pexpect.spawn, secret: str):
    """TOTP を入力する（シークレットがあれば自動生成）"""
    if secret:
        code = show_totp(secret)
        child.sendline(code)
        print_info("TOTP を自動入力しました")
    else:
        console.print("[bold magenta]Verification code を入力してください:[/bold magenta]", end=" ")
        code = Prompt.ask("")
        child.sendline(code)


# ======================================================================
# 完了メッセージ
# ======================================================================

def _show_completion_message():
    """完了後の次のアクションを案内"""
    console.print()
    console.print(Panel(
        "[bold green]全コマンドの実行が完了しました！[/bold green]\n\n"
        "[bold]次のステップ:[/bold]\n"
        "1. STG画面でチェックする\n"
        "   • 正しい更新日が表示されているか\n"
        "   • 最新Qの数値が表示されているか\n"
        "   • 四半期、半期、年次が表示されているか\n\n"
        "2. 〔ベンチマークマスタ〕『STG-PR依頼ログ』\n"
        "   • O列「コマンドステータス」をプルダウンで選択\n"
        "   [dim]（最新データ更新・アサイン中）→ [bold]完了[/bold]\n"
        "   （最新データ更新・アサインなし）→ [bold]STGアップロード着手済[/bold]\n"
        "   （新規作成）→ [bold]STGアップロード着手済[/bold][/dim]\n\n"
        "3. ミッションタスクをクローズする",
        title="[bold green]完了[/bold green]",
        border_style="green"
    ))


# ======================================================================
# CLI エントリーポイント
# ======================================================================

@click.command()
@click.option(
    "--config", "-c",
    default="config.yaml",
    show_default=True,
    help="設定ファイルのパス"
)
@click.option(
    "--dry-run",
    is_flag=True,
    default=False,
    help="コマンドを実行せず、内容を表示するだけ"
)
@click.option(
    "--step",
    is_flag=True,
    default=False,
    help="各ステップを確認しながら進めるガイドモード（自動接続なし）"
)
@click.option(
    "--show-totp",
    is_flag=True,
    default=False,
    help="設定ファイルのTOTPシークレットからワンタイムパスを表示する"
)
def main(config, dry_run, step, show_totp):
    """
    STGアップロード コマンド自動実行ツール

    \b
    モード:
      (オプションなし)  自動実行モード: pexpect で SSH〜コマンドを自動化
      --step            ステップ確認モード: コマンドを案内しながら手動実行をサポート
      --dry-run         ドライランモード: コマンドを確認するだけ（実行しない）
      --show-totp       TOTP確認モード: ワンタイムパスを表示するだけ
    """
    print_header()

    cfg = load_config(config)

    # TOTP確認のみ
    if show_totp:
        secret = cfg.get("ssh", {}).get("totp_secret", "")
        if not secret:
            print_error("config.yaml の ssh.totp_secret が設定されていません")
            sys.exit(1)
        show_totp_fn(secret)
        return

    validate_config(cfg)

    # コマンド一覧を表示
    _show_command_summary(cfg)

    if dry_run:
        run_dry_run(cfg)
    elif step:
        run_step_mode(cfg)
    else:
        confirmed = Confirm.ask(
            "\n[bold]自動実行モードで接続・コマンド実行を開始しますか？[/bold]",
            default=True
        )
        if confirmed:
            run_auto_mode(cfg)
        else:
            print_info("キャンセルしました。--step オプションでガイドモードも使えます")


def show_totp_fn(secret: str):
    """TOTP表示コマンド用"""
    console.print(Panel.fit(
        "[bold]Google Authenticator ワンタイムパス[/bold]",
        border_style="magenta"
    ))
    for _ in range(3):
        show_totp(secret)
        time.sleep(1)


def _show_command_summary(config: dict):
    """設定内容のサマリーを表示"""
    aws = config["aws"]
    commands = config["import_commands"]
    ssh = config["ssh"]

    table = Table(title="設定サマリー", border_style="dim")
    table.add_column("項目", style="cyan", no_wrap=True)
    table.add_column("値", style="white")

    table.add_row("踏み台", ssh.get("bastion_host", "-"))
    table.add_row("AWSenv", aws["env"])
    table.add_row("クラスター", aws.get("cluster_name", f"kpiee-{aws['env']}"))
    table.add_row("コンテナ", aws.get("container_name", f"kpiee-{aws['env']}-rails"))
    table.add_row("TOTP自動入力", "有効" if ssh.get("totp_secret") else "無効（手動入力）")
    table.add_row("取り込みコマンド数", str(len(commands)))

    console.print(table)
    console.print()

    cmd_table = Table(title="取り込みコマンド一覧", border_style="dim")
    cmd_table.add_column("No", style="dim", width=4)
    cmd_table.add_column("名前", style="cyan")
    cmd_table.add_column("タイムアウト", style="dim", width=10)
    cmd_table.add_column("コマンド（先頭50文字）", style="yellow")

    for i, cmd in enumerate(commands, 1):
        preview = cmd["command"][:50] + ("..." if len(cmd["command"]) > 50 else "")
        cmd_table.add_row(
            str(i),
            cmd["name"],
            f"{cmd.get('timeout', 60)}秒",
            preview
        )

    console.print(cmd_table)
    console.print()


if __name__ == "__main__":
    main()
