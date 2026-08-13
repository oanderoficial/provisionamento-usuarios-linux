#!/usr/bin/env python3

import csv
import os
import shlex
import socket
import threading
import time
import uuid
from concurrent.futures import ThreadPoolExecutor, as_completed
from datetime import datetime
from pathlib import Path

import paramiko
from dotenv import load_dotenv


BASE_DIR = Path(__file__).resolve().parent

ARQUIVO_SERVIDORES = BASE_DIR / "servidores.txt"
ARQUIVO_SHELL = BASE_DIR / "configurar_user.sh"
ARQUIVO_RESULTADO = BASE_DIR / "resultado_user.csv"
ENV_FILE = BASE_DIR / ".env"

load_dotenv(dotenv_path=ENV_FILE)

NOVO_USUARIO = "USER"
NOVA_SENHA = os.getenv("USER_PASSWORD", "").strip()

MAX_THREADS = int(os.getenv("MAX_THREADS", "10"))

SSH_TIMEOUT = int(os.getenv("SSH_TIMEOUT", "20"))
SSH_AUTH_TIMEOUT = int(os.getenv("SSH_AUTH_TIMEOUT", "20"))
SSH_BANNER_TIMEOUT = int(os.getenv("SSH_BANNER_TIMEOUT", "30"))
SSH_RETRIES = max(1, int(os.getenv("SSH_RETRIES", "2")))
SSH_RETRY_DELAY = float(os.getenv("SSH_RETRY_DELAY", "1.5"))

REMOTE_COMMAND_TIMEOUT = int(os.getenv("REMOTE_COMMAND_TIMEOUT", "180"))

SSH_ALLOW_AGENT = os.getenv("SSH_ALLOW_AGENT", "false").strip().lower() in {
    "1", "true", "yes", "sim", "s"
}

SSH_LOOK_FOR_KEYS = os.getenv("SSH_LOOK_FOR_KEYS", "false").strip().lower() in {
    "1", "true", "yes", "sim", "s"
}

_THREAD_CONTEXT = threading.local()
_PRINT_LOCK = threading.Lock()


def log(mensagem=""):
    host = getattr(_THREAD_CONTEXT, "host", None)
    prefixo = f"[{host}] " if host else ""

    with _PRINT_LOCK:
        print(f"{prefixo}{mensagem}", flush=True)


def detalhe_excecao(erro):
    texto = str(erro).strip()

    if texto:
        return f"{type(erro).__name__}: {texto}"

    return f"{type(erro).__name__}: {erro!r}"


def carregar_credenciais_ssh():
    valor = os.getenv("SSH_CREDENTIALS", "").strip()

    if not valor:
        raise RuntimeError(
            "SSH_CREDENTIALS não encontrada ou vazia no .env"
        )

    credenciais = []
    vistos = set()

    for indice, item in enumerate(valor.split(","), start=1):
        item = item.strip()

        if not item:
            continue

        if ":" not in item:
            raise RuntimeError(
                f"Credencial #{indice} inválida. "
                'Use SSH_CREDENTIALS="usuario:senha,usuario:senha"'
            )

        usuario, senha = item.split(":", 1)
        usuario = usuario.strip()

        if not usuario or not senha:
            raise RuntimeError(
                f"Credencial #{indice} inválida: usuário/senha vazios"
            )

        # Evita repetir exatamente a mesma credencial.
        chave = (usuario, senha)

        if chave in vistos:
            continue

        vistos.add(chave)

        credenciais.append({
            "usuario": usuario,
            "senha": senha,
        })

    if not credenciais:
        raise RuntimeError("Nenhuma credencial SSH válida encontrada")

    return credenciais


CREDENCIAIS = carregar_credenciais_ssh()


def ocultar_segredos(texto):
    if not texto:
        return texto

    segredos = [NOVA_SENHA]
    segredos.extend(
        credencial["senha"]
        for credencial in CREDENCIAIS
    )

    resultado = texto

    for segredo in segredos:
        if segredo:
            resultado = resultado.replace(
                segredo,
                "***",
            )

    return resultado


def carregar_servidores():
    if not ARQUIVO_SERVIDORES.exists():
        raise FileNotFoundError(
            f"Arquivo não encontrado: {ARQUIVO_SERVIDORES}"
        )

    with ARQUIVO_SERVIDORES.open("r", encoding="utf-8") as arquivo:
        servidores = [
            linha.strip()
            for linha in arquivo
            if linha.strip() and not linha.lstrip().startswith("#")
        ]

    # Remove duplicados preservando a ordem.
    return list(dict.fromkeys(servidores))


def executar(
    client,
    comando,
    stdin_data=None,
    timeout=30,
    get_pty=False,
):
    stdin = stdout = stderr = None

    try:
        stdin, stdout, stderr = client.exec_command(
            comando,
            timeout=timeout,
            get_pty=get_pty,
        )

        if stdin_data is not None:
            stdin.write(stdin_data)
            stdin.flush()

            try:
                stdin.channel.shutdown_write()
            except Exception:
                pass

        saida = stdout.read().decode(
            "utf-8",
            errors="replace",
        ).strip()

        erro = stderr.read().decode(
            "utf-8",
            errors="replace",
        ).strip()

        codigo = stdout.channel.recv_exit_status()

        saida = ocultar_segredos(saida)
        erro = ocultar_segredos(erro)

        return codigo, saida, erro

    except (socket.timeout, TimeoutError):
        try:
            if stdout is not None:
                stdout.channel.close()
        except Exception:
            pass

        return 124, "", f"TIMEOUT após {timeout}s"


def verificar_elevacao(client, senha_login):
    # Já é root?
    codigo, saida, _ = executar(
        client,
        "id -u",
        timeout=15,
    )

    if codigo == 0 and saida.strip() == "0":
        return "root", None

    # sudo disponível?
    codigo, _, erro = executar(
        client,
        "command -v sudo >/dev/null 2>&1",
        timeout=15,
    )

    if codigo != 0:
        return None, "sudo não está instalado/disponível"

    # Primeiro NOPASSWD.
    codigo, _, erro = executar(
        client,
        "sudo -n true",
        timeout=20,
        get_pty=True,
    )

    if codigo == 0:
        return "sudo_nopasswd", None

    # Depois sudo com a senha da credencial SSH.
    codigo, saida, erro = executar(
        client,
        "sudo -S -p '' true",
        stdin_data=senha_login + "\n",
        timeout=20,
        get_pty=True,
    )

    if codigo == 0:
        return "sudo_password", None

    detalhe = erro or saida or "sudo recusado sem mensagem"
    return None, detalhe


def conectar_com_root(host):
    falhas_auth = []
    falhas_root = []
    falhas_conexao = []

    for credencial in CREDENCIAIS:
        usuario = credencial["usuario"]
        senha = credencial["senha"]

        for tentativa in range(1, SSH_RETRIES + 1):
            log(
                f"Tentando SSH: {usuario} "
                f"({tentativa}/{SSH_RETRIES})"
            )

            client = paramiko.SSHClient()
            client.load_system_host_keys()
            client.set_missing_host_key_policy(paramiko.AutoAddPolicy())

            try:
                client.connect(
                    hostname=host,
                    port=22,
                    username=usuario,
                    password=senha,
                    timeout=SSH_TIMEOUT,
                    auth_timeout=SSH_AUTH_TIMEOUT,
                    banner_timeout=SSH_BANNER_TIMEOUT,
                    allow_agent=SSH_ALLOW_AGENT,
                    look_for_keys=SSH_LOOK_FOR_KEYS,
                )

            except paramiko.AuthenticationException as erro:
                detalhe = detalhe_excecao(erro)
                falhas_auth.append(f"{usuario}: {detalhe}")
                log(f"[AUTH RECUSADA] {usuario}: {detalhe}")
                client.close()
                break

            except (
                socket.timeout,
                socket.gaierror,
                paramiko.ssh_exception.NoValidConnectionsError,
            ) as erro:
                detalhe = detalhe_excecao(erro)
                falhas_conexao.append(
                    f"{usuario} tentativa {tentativa}: {detalhe}"
                )
                log(f"[ERRO CONEXÃO] {detalhe}")
                client.close()

                if tentativa < SSH_RETRIES:
                    time.sleep(SSH_RETRY_DELAY)
                    continue

                break

            except paramiko.SSHException as erro:
                detalhe = detalhe_excecao(erro)
                falhas_conexao.append(
                    f"{usuario} tentativa {tentativa}: {detalhe}"
                )
                log(f"[ERRO SSH] {detalhe}")
                client.close()

                if tentativa < SSH_RETRIES:
                    time.sleep(SSH_RETRY_DELAY)
                    continue

                break

            except Exception as erro:
                detalhe = detalhe_excecao(erro)
                falhas_conexao.append(f"{usuario}: {detalhe}")
                log(f"[ERRO INESPERADO SSH] {detalhe}")
                client.close()
                break

            log(f"[OK SSH] Login realizado com {usuario}")

            modo_root, erro_root = verificar_elevacao(
                client,
                senha,
            )

            if modo_root is not None:
                log(
                    f"[OK ROOT] elevação disponível "
                    f"(modo={modo_root})"
                )
                return client, usuario, senha, modo_root, None

            falhas_root.append(f"{usuario}: {erro_root}")
            log(f"[SEM ROOT] {usuario}: {erro_root}")
            client.close()
            break

    if falhas_root:
        detalhe = (
            "SSH_OK_SEM_ROOT: "
            + " | ".join(falhas_root)
        )
    elif falhas_conexao:
        detalhe = (
            "SEM_ACESSO_SSH: "
            + " | ".join(falhas_conexao[-5:])
        )

        if falhas_auth:
            detalhe += " | AUTH: " + " | ".join(falhas_auth)
    else:
        detalhe = (
            "AUTENTICACAO_SSH_RECUSADA: "
            + " | ".join(falhas_auth)
        )

    return None, None, None, None, detalhe


def enviar_shell(client, host):
    remote_path = (
        f"/tmp/config_USER_"
        f"{uuid.uuid4().hex}.sh"
    )

    sftp = client.open_sftp()

    try:
        sftp.put(str(ARQUIVO_SHELL), remote_path)
        sftp.chmod(remote_path, 0o700)
    finally:
        sftp.close()

    log(f"[OK] Shell enviado para {remote_path}")

    return remote_path


def remover_shell(client, remote_path):
    try:
        sftp = client.open_sftp()

        try:
            sftp.remove(remote_path)
        finally:
            sftp.close()

    except Exception:
        # Tentativa adicional simples.
        executar(
            client,
            f"rm -f {shlex.quote(remote_path)}",
            timeout=15,
        )


def executar_shell(
    client,
    remote_path,
    senha_login,
    modo_root,
):
    caminho = shlex.quote(remote_path)

    if modo_root == "root":
        comando = f"bash {caminho}"
        entrada = NOVA_SENHA + "\n"

    elif modo_root == "sudo_nopasswd":
        comando = f"sudo -n bash {caminho}"
        entrada = NOVA_SENHA + "\n"

    else:
        # 1ª linha -> sudo
        # 2ª linha -> shell configurar_user.sh
        comando = f"sudo -S -p '' bash {caminho}"
        entrada = senha_login + "\n" + NOVA_SENHA + "\n"

    log("[EXEC] Executando shell de configuração")

    return executar(
        client,
        comando,
        stdin_data=entrada,
        timeout=REMOTE_COMMAND_TIMEOUT,
        get_pty=True,
    )


def interpretar_resultado(codigo, saida, erro):
    linhas = [
        linha.strip()
        for linha in saida.splitlines()
        if linha.strip()
    ]

    dados = {}

    for linha in linhas:
        if "=" not in linha:
            continue

        chave, valor = linha.split("=", 1)

        if chave in {
            "RESULT",
            "ERROR_CODE",
            "ERROR_DETAIL",
            "USER",
            "USER_ACTION",
            "GROUP",
            "GROUP_ACTION",
            "HOME",
            "SHELL",
            "MAX_DAYS",
            "SUDO_NOPASSWD",
            "SUDO_SU_ROOT",
        }:
            dados[chave] = valor

    if codigo == 0 and dados.get("RESULT") == "OK":
        acao = dados.get("USER_ACTION", "OK")
        grupo = dados.get("GROUP", "-")

        detalhe = (
            f"{acao}; grupo={grupo}; "
            "chage=99999; sudo NOPASSWD=OK; "
            "sudo su -=OK"
        )

        return True, grupo, detalhe

    detalhe = dados.get("ERROR_DETAIL")

    if not detalhe:
        detalhe = erro or saida or f"shell retornou código {codigo}"

    codigo_erro = dados.get("ERROR_CODE")

    if codigo_erro:
        detalhe = f"shell erro {codigo_erro}: {detalhe}"

    return False, dados.get("GROUP", "-"), detalhe


def processar_servidor(servidor):
    _THREAD_CONTEXT.host = servidor
    log("Iniciando")

    (
        client,
        usuario_login,
        senha_login,
        modo_root,
        erro,
    ) = conectar_com_root(servidor)

    if client is None:
        log(f"[NÃO VALIDADO] {erro}")

        return {
            "servidor": servidor,
            "usuario_login": "-",
            "status": "NAO_VALIDADO",
            "grupo": "-",
            "detalhe": erro,
        }

    remote_path = None

    try:
        remote_path = enviar_shell(client, servidor)

        codigo, saida, erro_shell = executar_shell(
            client,
            remote_path,
            senha_login,
            modo_root,
        )

        sucesso, grupo, detalhe = interpretar_resultado(
            codigo,
            saida,
            erro_shell,
        )

        if sucesso:
            status = "CONCLUIDO"
            log(f"[SUCESSO] {detalhe}")
        else:
            status = "VERIFICAR"
            log(f"[ERRO] {detalhe}")

        return {
            "servidor": servidor,
            "usuario_login": usuario_login,
            "status": status,
            "grupo": grupo,
            "detalhe": detalhe,
        }

    except Exception as erro:
        detalhe = detalhe_excecao(erro)
        log(f"[ERRO] {detalhe}")

        return {
            "servidor": servidor,
            "usuario_login": usuario_login or "-",
            "status": "VERIFICAR",
            "grupo": "-",
            "detalhe": detalhe,
        }

    finally:
        if remote_path:
            remover_shell(client, remote_path)

        client.close()


def gerar_csv(resultados):
    with ARQUIVO_RESULTADO.open(
        "w",
        newline="",
        encoding="utf-8",
    ) as arquivo:
        campos = [
            "servidor",
            "usuario_login",
            "status",
            "grupo",
            "detalhe",
        ]

        writer = csv.DictWriter(
            arquivo,
            fieldnames=campos,
            delimiter=";",
        )

        writer.writeheader()
        writer.writerows(resultados)


def exibir_resumo(resultados, quantidade_threads):
    concluidos = [
        item
        for item in resultados
        if item["status"] == "CONCLUIDO"
    ]

    problemas = [
        item
        for item in resultados
        if item["status"] != "CONCLUIDO"
    ]

    print()
    print("=" * 120)
    print(" RESUMO FINAL")
    print("=" * 120)

    print()
    print(
        f" [OK] CONFIGURAÇÃO CONCLUÍDA "
        f"({len(concluidos)})"
    )
    print("-" * 120)

    if concluidos:
        for item in concluidos:
            print(
                f"{item['servidor']:<35} "
                f"{item['usuario_login']:<15} "
                f"{item['grupo']:<10} "
                f"{item['detalhe']}"
            )
    else:
        print(" Nenhum servidor concluído.")

    print()
    print(
        f" [VERIFICAR] NÃO EXECUTADO OU COM PROBLEMA "
        f"({len(problemas)})"
    )
    print("-" * 120)

    if problemas:
        for item in problemas:
            print(
                f"{item['servidor']:<35} "
                f"{item['usuario_login']:<15} "
                f"{item['status']:<14} "
                f"{item['detalhe']}"
            )
    else:
        print(" Nenhum servidor para verificar.")

    print()
    print("=" * 120)
    print(f" Total:       {len(resultados)}")
    print(f" Concluídos:  {len(concluidos)}")
    print(f" Verificar:   {len(problemas)}")
    print(f" Threads:     {quantidade_threads}")
    print(f" CSV:         {ARQUIVO_RESULTADO}")
    print(
        " Finalizado:",
        datetime.now().strftime("%d/%m/%Y %H:%M:%S"),
    )


def main():
    if not NOVA_SENHA:
        raise RuntimeError(
            "USER_PASSWORD não encontrada no .env"
        )

    if not ARQUIVO_SHELL.exists():
        raise FileNotFoundError(
            f"Shell não encontrado: {ARQUIVO_SHELL}"
        )

    servidores = carregar_servidores()

    if not servidores:
        print("Nenhum servidor encontrado.")
        return

    quantidade_threads = min(
        MAX_THREADS,
        len(servidores),
    )

    resultados = []

    print()
    print("=" * 80)
    print(f" CONFIGURAÇÃO DO {NOVO_USUARIO}")
    print(f" Servidores: {len(servidores)}")
    print(f" Threads: {quantidade_threads}")
    print(f" Shell: {ARQUIVO_SHELL.name}")
    print(
        " Estratégia: envia 1 shell -> executa como root -> "
        "coleta resultado"
    )
    print("=" * 80)

    with ThreadPoolExecutor(
        max_workers=quantidade_threads
    ) as executor:
        futuros = {
            executor.submit(
                processar_servidor,
                servidor,
            ): servidor
            for servidor in servidores
        }

        for futuro in as_completed(futuros):
            servidor = futuros[futuro]

            try:
                resultado = futuro.result()

            except Exception as erro:
                resultado = {
                    "servidor": servidor,
                    "usuario_login": "-",
                    "status": "NAO_VALIDADO",
                    "grupo": "-",
                    "detalhe": detalhe_excecao(erro),
                }

            resultados.append(resultado)

    ordem = {
        servidor: indice
        for indice, servidor in enumerate(servidores)
    }

    resultados.sort(
        key=lambda item: ordem.get(
            item["servidor"],
            999999,
        )
    )

    gerar_csv(resultados)
    exibir_resumo(
        resultados,
        quantidade_threads,
    )


if __name__ == "__main__":
    main()
