import os
import posixpath
import shlex
import tempfile
import zipfile
from typing import List

import paramiko
from fastapi import FastAPI, File, Form, HTTPException, UploadFile
from fastapi.middleware.cors import CORSMiddleware
from pydantic import BaseModel, Field

app = FastAPI(title="THEMOY Bot Controller API", version="1.0.0")

app.add_middleware(
    CORSMiddleware,
    allow_origins=["*"],
    allow_credentials=False,
    allow_methods=["*"],
    allow_headers=["*"],
)


class BotControlRequest(BaseModel):
    host: str = Field(..., min_length=1)
    port: int = Field(default=22, ge=1, le=65535)
    username: str = Field(..., min_length=1)
    password: str = Field(..., min_length=1)
    bot_dir: str = Field(default="/root/telegram_bot", min_length=1)
    entry_file: str = Field(default="bot.py", min_length=1)


def open_ssh_client(host: str, port: int, username: str, password: str) -> paramiko.SSHClient:
    client = paramiko.SSHClient()
    client.set_missing_host_key_policy(paramiko.AutoAddPolicy())
    client.connect(
        hostname=host.strip(),
        port=int(port),
        username=username.strip(),
        password=password,
        timeout=15,
        banner_timeout=15,
        auth_timeout=15,
    )
    return client


def exec_remote(client: paramiko.SSHClient, command: str) -> tuple[int, str, str]:
    _, stdout, stderr = client.exec_command(command, timeout=30)
    exit_code = stdout.channel.recv_exit_status()
    out_text = stdout.read().decode("utf-8", errors="replace").strip()
    err_text = stderr.read().decode("utf-8", errors="replace").strip()
    return exit_code, out_text, err_text


def sanitize_remote_dir(bot_dir: str) -> str:
    cleaned = posixpath.normpath(bot_dir.strip())
    if not cleaned.startswith("/"):
        cleaned = "/" + cleaned
    if cleaned in ("/", "/root", "/etc", "/bin", "/usr", "/var"):
        raise HTTPException(
            status_code=400,
            detail="Usa una subcarpeta dedicada para el bot (por ejemplo /root/telegram_bot).",
        )
    return cleaned


def sanitize_entry_file(entry_file: str) -> str:
    cleaned = posixpath.basename(entry_file.strip())
    if not cleaned or cleaned in (".", ".."):
        raise HTTPException(status_code=400, detail="Nombre de archivo principal inválido.")
    return cleaned


def is_bot_running(client: paramiko.SSHClient, bot_dir: str, entry_file: str) -> bool:
    script_path = posixpath.join(bot_dir, entry_file)
    pattern = f"python3 {script_path}"
    code, out, _ = exec_remote(client, f"pgrep -f {shlex.quote(pattern)} || true")
    return code == 0 and bool(out.strip())


def start_bot_process(client: paramiko.SSHClient, bot_dir: str, entry_file: str) -> tuple[bool, str]:
    script_path = posixpath.join(bot_dir, entry_file)
    log_path = posixpath.join(bot_dir, "bot.log")
    cmd = (
        f"mkdir -p {shlex.quote(bot_dir)} && "
        f"test -f {shlex.quote(script_path)} && "
        f"cd {shlex.quote(bot_dir)} && "
        f"nohup python3 -u {shlex.quote(script_path)} >> {shlex.quote(log_path)} 2>&1 < /dev/null & "
        f"sleep 1 && pgrep -f {shlex.quote(f'python3 {script_path}')} || true"
    )
    code, out, err = exec_remote(client, cmd)
    if code != 0 and "test -f" in err:
        return False, f"No existe {script_path} en el servidor."
    running = bool(out.strip())
    summary = f"PID(s): {out.strip()}" if running else (err or "No se pudo confirmar el proceso del bot.")
    return running, summary


def stop_bot_process(client: paramiko.SSHClient, bot_dir: str, entry_file: str) -> str:
    script_path = posixpath.join(bot_dir, entry_file)
    pattern = f"python3 {script_path}"
    cmd = f"pkill -f {shlex.quote(pattern)} || true; sleep 1; pgrep -f {shlex.quote(pattern)} || true"
    _, out, _ = exec_remote(client, cmd)
    return "Bot detenido." if not out.strip() else f"Procesos aún activos: {out.strip()}"


@app.get("/health")
def health_check():
    return {"ok": True, "service": "THEMOY Bot Controller API"}


@app.post("/bot/start")
def bot_start(req: BotControlRequest):
    bot_dir = sanitize_remote_dir(req.bot_dir)
    entry_file = sanitize_entry_file(req.entry_file)
    try:
        with open_ssh_client(req.host, req.port, req.username, req.password) as ssh:
            if is_bot_running(ssh, bot_dir, entry_file):
                return {"ok": True, "running": True, "message": f"{entry_file} ya estaba corriendo.", "output": ""}
            running, info = start_bot_process(ssh, bot_dir, entry_file)
            if not running:
                raise HTTPException(status_code=400, detail=info)
            return {"ok": True, "running": True, "message": f"Bot ({entry_file}) iniciado.", "output": info}
    except HTTPException:
        raise
    except Exception as exc:
        raise HTTPException(status_code=500, detail=str(exc)) from exc


@app.post("/bot/stop")
def bot_stop(req: BotControlRequest):
    bot_dir = sanitize_remote_dir(req.bot_dir)
    entry_file = sanitize_entry_file(req.entry_file)
    try:
        with open_ssh_client(req.host, req.port, req.username, req.password) as ssh:
            msg = stop_bot_process(ssh, bot_dir, entry_file)
            still_running = is_bot_running(ssh, bot_dir, entry_file)
            return {"ok": True, "running": still_running, "message": msg, "output": ""}
    except Exception as exc:
        raise HTTPException(status_code=500, detail=str(exc)) from exc


@app.post("/bot/restart")
def bot_restart(req: BotControlRequest):
    bot_dir = sanitize_remote_dir(req.bot_dir)
    entry_file = sanitize_entry_file(req.entry_file)
    try:
        with open_ssh_client(req.host, req.port, req.username, req.password) as ssh:
            stop_bot_process(ssh, bot_dir, entry_file)
            running, info = start_bot_process(ssh, bot_dir, entry_file)
            if not running:
                raise HTTPException(status_code=400, detail=info)
            return {"ok": True, "running": True, "message": f"Bot ({entry_file}) reiniciado.", "output": info}
    except HTTPException:
        raise
    except Exception as exc:
        raise HTTPException(status_code=500, detail=str(exc)) from exc


@app.post("/bot/update")
async def bot_update(
    host: str = Form(...),
    port: int = Form(22),
    username: str = Form(...),
    password: str = Form(...),
    bot_dir: str = Form("/root/telegram_bot"),
    entry_file: str = Form("bot.py"),
    restart: bool = Form(True),
    files: List[UploadFile] = File(...),
):
    safe_dir = sanitize_remote_dir(bot_dir)
    safe_entry = sanitize_entry_file(entry_file)
    if not files:
        raise HTTPException(status_code=400, detail="No se recibieron archivos.")

    uploaded_names: List[str] = []

    try:
        with open_ssh_client(host, port, username, password) as ssh:
            exec_remote(ssh, f"mkdir -p {shlex.quote(safe_dir)}")
            sftp = ssh.open_sftp()
            try:
                for upload in files:
                    raw_name = posixpath.basename(upload.filename or "")
                    if not raw_name or raw_name in (".", ".."):
                        continue

                    content = await upload.read()
                    if raw_name.lower().endswith(".zip"):
                        with tempfile.TemporaryDirectory() as tmpdir:
                            zip_path = os.path.join(tmpdir, "bundle.zip")
                            with open(zip_path, "wb") as f:
                                f.write(content)
                            with zipfile.ZipFile(zip_path, "r") as zf:
                                zf.extractall(tmpdir)
                            for root_dir, _, filenames in os.walk(tmpdir):
                                for fname in filenames:
                                    if fname == "bundle.zip":
                                        continue
                                    local_file = os.path.join(root_dir, fname)
                                    rel_path = os.path.relpath(local_file, tmpdir).replace("\\", "/")
                                    rel_parts = [p for p in rel_path.split("/") if p not in ("", ".", "..")]
                                    if not rel_parts:
                                        continue
                                    remote_sub = posixpath.join(safe_dir, *rel_parts[:-1]) if len(rel_parts) > 1 else safe_dir
                                    exec_remote(ssh, f"mkdir -p {shlex.quote(remote_sub)}")
                                    remote_file = posixpath.join(remote_sub, rel_parts[-1])
                                    sftp.put(local_file, remote_file)
                                    uploaded_names.append("/".join(rel_parts))
                    else:
                        remote_file = posixpath.join(safe_dir, raw_name)
                        with sftp.open(remote_file, "wb") as remote_fp:
                            remote_fp.write(content)
                        uploaded_names.append(raw_name)
            finally:
                sftp.close()

            running = is_bot_running(ssh, safe_dir, safe_entry)
            output_msg = ""
            if restart:
                stop_bot_process(ssh, safe_dir, safe_entry)
                running, info = start_bot_process(ssh, safe_dir, safe_entry)
                output_msg = info
                if not running:
                    return {
                        "ok": True,
                        "running": False,
                        "uploaded": uploaded_names,
                        "message": f"Archivos subidos a {safe_dir}, pero el bot no arrancó: {info}",
                        "output": output_msg,
                    }

            return {
                "ok": True,
                "running": running,
                "uploaded": uploaded_names,
                "message": f"Archivos actualizados en {safe_dir}.",
                "output": output_msg,
            }
    except HTTPException:
        raise
    except Exception as exc:
        raise HTTPException(status_code=500, detail=str(exc)) from exc
