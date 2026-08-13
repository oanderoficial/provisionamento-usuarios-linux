#!/usr/bin/env bash
set -Eeuo pipefail

# ============================================================
# Configuração idempotente do usuário USER
# Deve ser executado como root.
#
# A senha do USER é recebida via STDIN e NÃO aparece
# na linha de comando nem no histórico.
# ============================================================

USUARIO="USER"
GRUPO="sudo"
SHELL_USUARIO="/bin/bash"
COMENTARIO="Ansible - SOLICITAÇÃO"
HOME_USUARIO="/home/${USUARIO}"
SUDOERS_FILE="/etc/sudoers.d/${USUARIO}"
TMP_SUDOERS=""

erro() {
    local codigo="$1"
    shift
    echo "RESULT=ERROR"
    echo "ERROR_CODE=${codigo}"
    echo "ERROR_DETAIL=$*"
    exit "$codigo"
}

cleanup() {
    unset SENHA_USUARIO 2>/dev/null || true

    if [[ -n "${TMP_SUDOERS:-}" && -f "${TMP_SUDOERS}" ]]; then
        rm -f "${TMP_SUDOERS}" || true
    fi
}
trap cleanup EXIT

if [[ "${EUID}" -ne 0 ]]; then
    erro 10 "O shell precisa ser executado como root."
fi

# Senha vem do Python pela entrada padrão.
if ! IFS= read -r SENHA_USUARIO; then
    erro 11 "Não foi possível receber a senha do usuário via STDIN."
fi

if [[ -z "${SENHA_USUARIO}" ]]; then
    erro 12 "Senha do usuário recebida vazia."
fi

for cmd in \
    getent id groupadd useradd usermod chpasswd chage \
    chmod chown install su sudo visudo awk cut grep stat \
    mktemp mv rm tail
do
    command -v "${cmd}" >/dev/null 2>&1 \
        || erro 20 "Comando obrigatório não encontrado: ${cmd}"
done

# ------------------------------------------------------------
# 1. Garantir o grupo sudo
# ------------------------------------------------------------
if getent group "${GRUPO}" >/dev/null 2>&1; then
    GRUPO_ACAO="EXISTENTE"
else
    groupadd "${GRUPO}" \
        || erro 30 "Falha ao criar o grupo ${GRUPO}."
    GRUPO_ACAO="CRIADO"
fi

# ------------------------------------------------------------
# 2. Criar ou ajustar o usuário
# ------------------------------------------------------------
if id "${USUARIO}" >/dev/null 2>&1; then
    ACAO_USUARIO="AJUSTADO"

    HOME_ATUAL="$(getent passwd "${USUARIO}" | cut -d: -f6)"

    usermod \
        -g "${GRUPO}" \
        -s "${SHELL_USUARIO}" \
        -c "${COMENTARIO}" \
        "${USUARIO}" \
        || erro 40 "Falha ao ajustar grupo/shell/comentário do usuário."

    if [[ "${HOME_ATUAL}" != "${HOME_USUARIO}" ]]; then
        if [[ -n "${HOME_ATUAL}" && -d "${HOME_ATUAL}" && ! -e "${HOME_USUARIO}" ]]; then
            usermod -d "${HOME_USUARIO}" -m "${USUARIO}" \
                || erro 41 "Falha ao mover o home para ${HOME_USUARIO}."
        else
            usermod -d "${HOME_USUARIO}" "${USUARIO}" \
                || erro 42 "Falha ao ajustar o home para ${HOME_USUARIO}."
        fi
    fi
else
    ACAO_USUARIO="CRIADO"

    useradd \
        -m \
        -g "${GRUPO}" \
        -s "${SHELL_USUARIO}" \
        -c "${COMENTARIO}" \
        -d "${HOME_USUARIO}" \
        "${USUARIO}" \
        || erro 43 "Falha ao criar o usuário ${USUARIO}."
fi

# Garante o diretório home, sem fazer chown recursivo.
if [[ ! -d "${HOME_USUARIO}" ]]; then
    install \
        -d \
        -m 0750 \
        -o "${USUARIO}" \
        -g "${GRUPO}" \
        "${HOME_USUARIO}" \
        || erro 44 "Falha ao criar o diretório home."
fi

chown "${USUARIO}:${GRUPO}" "${HOME_USUARIO}" \
    || erro 45 "Falha ao ajustar owner/group do home."

chmod 0750 "${HOME_USUARIO}" \
    || erro 46 "Falha ao ajustar permissão do home."

# ------------------------------------------------------------
# 3. Senha e expiração
# ------------------------------------------------------------
printf '%s:%s\n' "${USUARIO}" "${SENHA_USUARIO}" | chpasswd \
    || erro 50 "Falha ao definir a senha com chpasswd."

unset SENHA_USUARIO

chage -M 99999 "${USUARIO}" \
    || erro 51 "Falha no chage -M 99999."

# ------------------------------------------------------------
# 4. Sudo sem senha diretamente para USER
# ------------------------------------------------------------
if [[ ! -d /etc/sudoers.d ]]; then
    install -d -m 0750 -o root -g root /etc/sudoers.d \
        || erro 60 "Falha ao criar /etc/sudoers.d."
fi

TMP_SUDOERS="$(mktemp "/etc/sudoers.d/.${USUARIO}.XXXXXX")" \
    || erro 61 "Falha ao criar sudoers temporário."

printf '%s\n' "${USUARIO} ALL=(ALL) NOPASSWD: ALL" > "${TMP_SUDOERS}"

chown root:root "${TMP_SUDOERS}" \
    || erro 62 "Falha ao ajustar owner do sudoers temporário."

chmod 0440 "${TMP_SUDOERS}" \
    || erro 63 "Falha ao ajustar permissão do sudoers temporário."

visudo -cf "${TMP_SUDOERS}" >/dev/null \
    || erro 64 "Regra sudoers temporária inválida."

mv -f "${TMP_SUDOERS}" "${SUDOERS_FILE}" \
    || erro 65 "Falha ao instalar ${SUDOERS_FILE}."

TMP_SUDOERS=""

chown root:root "${SUDOERS_FILE}" \
    || erro 66 "Falha ao ajustar owner de ${SUDOERS_FILE}."

chmod 0440 "${SUDOERS_FILE}" \
    || erro 67 "Falha ao ajustar permissão de ${SUDOERS_FILE}."

# Valida o arquivo instalado e também a configuração global do sudo.
visudo -cf "${SUDOERS_FILE}" >/dev/null \
    || erro 68 "Arquivo ${SUDOERS_FILE} inválido."

visudo -cf /etc/sudoers >/dev/null \
    || erro 69 "Configuração global do sudoers possui erro de sintaxe."

# ------------------------------------------------------------
# 5. Validação final
# ------------------------------------------------------------
GRUPO_ATUAL="$(id -gn "${USUARIO}")"
[[ "${GRUPO_ATUAL}" == "${GRUPO}" ]] \
    || erro 70 "Grupo primário incorreto: ${GRUPO_ATUAL}"

PASSWD_LINE="$(getent passwd "${USUARIO}")"
[[ -n "${PASSWD_LINE}" ]] \
    || erro 71 "Usuário não encontrado no getent passwd."

COMENTARIO_ATUAL="$(printf '%s\n' "${PASSWD_LINE}" | cut -d: -f5)"
HOME_ATUAL="$(printf '%s\n' "${PASSWD_LINE}" | cut -d: -f6)"
SHELL_ATUAL="$(printf '%s\n' "${PASSWD_LINE}" | cut -d: -f7)"

[[ "${COMENTARIO_ATUAL}" == "${COMENTARIO}" ]] \
    || erro 72 "Comentário incorreto: ${COMENTARIO_ATUAL}"

[[ "${HOME_ATUAL}" == "${HOME_USUARIO}" ]] \
    || erro 73 "Home incorreto: ${HOME_ATUAL}"

[[ "${SHELL_ATUAL}" == "${SHELL_USUARIO}" ]] \
    || erro 74 "Shell incorreto: ${SHELL_ATUAL}"

MAX_DIAS="$(getent shadow "${USUARIO}" | cut -d: -f5)"
[[ "${MAX_DIAS}" == "99999" ]] \
    || erro 75 "Max days incorreto no shadow: ${MAX_DIAS}"

SUDOERS_META="$(stat -c '%U:%G %a' "${SUDOERS_FILE}")"
[[ "${SUDOERS_META}" == "root:root 440" ]] \
    || erro 76 "Permissão/owner incorreto no sudoers: ${SUDOERS_META}"

grep -Fxq "${USUARIO} ALL=(ALL) NOPASSWD: ALL" "${SUDOERS_FILE}" \
    || erro 77 "Regra NOPASSWD esperada não encontrada."

# Testa exatamente o comportamento esperado:
# USER -> sudo su - -> root
if command -v timeout >/dev/null 2>&1; then
    UID_ROOT="$(
        timeout 25s \
        su -s /bin/bash "${USUARIO}" \
        -c "sudo -n su - -c 'id -u'" 2>&1 | tail -n 1
    )" || erro 78 "Teste de sudo su - falhou ou expirou."
else
    UID_ROOT="$(
        su -s /bin/bash "${USUARIO}" \
        -c "sudo -n su - -c 'id -u'" 2>&1 | tail -n 1
    )" || erro 78 "Teste de sudo su - falhou."
fi

[[ "${UID_ROOT}" == "0" ]] \
    || erro 79 "sudo su - não retornou UID 0. Retorno: ${UID_ROOT}"

# ------------------------------------------------------------
# Resultado padronizado para o Python
# ------------------------------------------------------------
echo "RESULT=OK"
echo "USER=${USUARIO}"
echo "USER_ACTION=${ACAO_USUARIO}"
echo "GROUP=${GRUPO}"
echo "GROUP_ACTION=${GRUPO_ACAO}"
echo "HOME=${HOME_USUARIO}"
echo "SHELL=${SHELL_USUARIO}"
echo "MAX_DAYS=99999"
echo "SUDO_NOPASSWD=OK"
echo "SUDO_SU_ROOT=OK"

exit 0
