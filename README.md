# Provisionamento de usuários Linux 

Esta automação tem como objetivo **padronizar a criação e configuração de um usuário administrativo em múltiplos servidores Linux**, reduzindo atividades manuais, divergências de configuração e erros operacionais.

A solução foi desenvolvida para:

- acessar uma lista de servidores remotamente via SSH;
- testar diferentes credenciais de acesso;
- validar se a conta utilizada possui capacidade de elevação para `root`;
- enviar um script Shell temporário ao servidor;
- criar ou ajustar o usuário administrativo;
- definir grupo, shell, diretório home e comentário;
- configurar senha e política de expiração;
- configurar acesso `sudo` sem solicitação de senha;
- validar se o usuário consegue executar `sudo su -` e obter acesso `root`;
- remover o script temporário após a execução;
- consolidar o resultado de todos os servidores em um relatório CSV.

O Shell foi desenvolvido de forma **idempotente**, ou seja, pode ser executado tanto em servidores onde o usuário ainda não existe quanto em servidores onde ele já está presente. Quando o usuário existe, seus parâmetros são ajustados para o padrão definido pela automação.

---

## O que essa automação resolve: 

Antes da automação, a configuração do usuário precisava ser realizada manualmente servidor por servidor.
Além do esforço operacional, esse processo poderia gerar diferenças entre servidores, como:

- grupo incorreto;
- shell diferente do padrão;
- home directory incorreto;
- ausência da regra de `sudo`;
- permissões incorretas no arquivo de `sudoers`;
- expiração de senha configurada incorretamente;
- usuário existente, porém configurado parcialmente.

A automação busca garantir que todos os servidores processados terminem com a **mesma configuração esperada**, além de fornecer evidências do resultado de cada execução.


# Componentes da solução

A solução é composta principalmente por dois scripts.

## `executar_config_user.py`

Responsável pela **orquestração da automação**.

Suas principais responsabilidades são:

- carregar as configurações e credenciais;
- carregar a lista de servidores;
- estabelecer as conexões SSH;
- testar as formas disponíveis de elevação para `root`;
- transferir o Shell de configuração;
- executar o Shell remotamente;
- interpretar o resultado;
- executar diversos servidores em paralelo;
- gerar o resumo final;
- gerar o arquivo CSV com os resultados.

O Python utiliza `Paramiko` para comunicação SSH e `python-dotenv` para leitura das configurações armazenadas no arquivo `.env`.

Os arquivos utilizados pelo programa são definidos no mesmo diretório da aplicação:

```text
servidores.txt
configurar_user.sh
resultado_user.csv
.env
executar_config_user.py
```

---

## `configurar_user.sh`

Responsável por executar efetivamente a **configuração do usuário dentro de cada servidor**.

O script deve ser executado com privilégios de `root`. A senha do usuário que será configurado é recebida pela entrada padrão (`STDIN`), evitando que ela seja colocada diretamente como argumento na linha de comando.

O Shell é responsável por:

1. validar os pré-requisitos;
2. garantir a existência do grupo;
3. criar ou corrigir o usuário;
4. configurar o diretório home;
5. configurar a senha;
6. configurar a expiração;
7. criar a regra `sudo`;
8. validar o arquivo `sudoers`;
9. validar a configuração final;
10. testar efetivamente o acesso `root`.

---

## Arquitetura 

```mermaid
flowchart TD

    A[servidores.txt] --> B[executar_config_user.py]
    C[.env] --> B
    D[configurar_user.sh] --> B

    B --> E[Conexão SSH]
    E --> F{SSH OK?}

    F -- Não --> G[NAO_VALIDADO]
    F -- Sim --> H{Acesso root?}

    H -- Root --> I[Executar configuração]
    H -- Sudo sem senha --> I
    H -- Sudo com senha --> I
    H -- Sem privilégio --> G

    I --> J[Enviar Shell via SFTP]
    J --> K[Executar Shell remoto]

    K --> L[Configurar grupo]
    L --> M[Criar ou ajustar usuário]
    M --> N[Configurar home e shell]
    N --> O[Configurar senha]
    O --> P[Configurar sudoers]
    P --> Q[Validar configuração]
    Q --> R[Testar acesso root]

    R --> S{Resultado}

    S -- OK --> T[CONCLUIDO]
    S -- Erro --> U[VERIFICAR]

    T --> V[Remover arquivo temporário]
    U --> V

    V --> W[Consolidar resultados]
    G --> W

    W --> X[resultado_user.csv]
    W --> Y[Resumo no terminal]
```

---

# Lista de servidores

Os servidores são obtidos através do arquivo:

```text
servidores.txt
```

Linhas vazias e linhas iniciadas por `#` são ignoradas.

A automação também remove servidores duplicados, preservando a ordem original do arquivo.

Exemplo:

```text
SERVER01
SERVER02
SERVER03

# Servidor temporariamente fora do escopo
# SERVER04
```

---

# Autenticação SSH

Para cada servidor, a automação testa as credenciais configuradas no `.env`.

O formato esperado é:

```text
SSH_CREDENTIALS="usuario1:senha1,usuario2:senha2"
```

O programa pode utilizar mais de uma credencial, permitindo que tente alternativas quando uma determinada conta não possui acesso ao servidor.

Também existem parâmetros configuráveis para:

```text
SSH_TIMEOUT
SSH_AUTH_TIMEOUT
SSH_BANNER_TIMEOUT
SSH_RETRIES
SSH_RETRY_DELAY
```

Dessa forma, falhas temporárias de conexão podem ser testadas novamente antes que o servidor seja marcado como não acessível.

---

## Configuração antes da execução

Antes de executar a automação, revise as configurações dos scripts e do arquivo .env.
O usuário que será criado ou ajustado nos servidores está atualmente definido diretamente nos arquivos da aplicação.

No arquivo <strong> executar_config_user.py </strong>:


```python
NOVO_USUARIO = "USER"
```
No arquivo <strong> configurar_user.sh </strong> :

```bash
USUARIO="USER"
GRUPO="sudo"
SHELL_USUARIO="/bin/bash"
COMENTARIO="Ansible - SOLICITAÇÃO"
```

Altere o valor de <strong> USER </strong> para o usuário que deverá ser configurado nos servidores.

<strong> Importante:</strong> o mesmo nome de usuário deve ser configurado tanto no executar_config_user.py quanto no configurar_user.sh.

---
## .env.exemple

```.env
# ============================================================
# Credenciais SSH
# ============================================================
# Formato:
# SSH_CREDENTIALS="usuario1:senha1,usuario2:senha2"
#
# A automação tentará as credenciais na ordem informada.
SSH_CREDENTIALS="usuario_admin:senha_exemplo,usuario_suporte:senha_exemplo"


# ============================================================
# Senha do usuário que será configurado
# ============================================================
USER_PASSWORD="senha_exemplo_usuario"


# ============================================================
# Paralelismo
# ============================================================
# Quantidade máxima de servidores processados simultaneamente.
MAX_THREADS=10


# ============================================================
# Configurações SSH
# ============================================================

# Timeout para estabelecimento da conexão SSH.
SSH_TIMEOUT=20

# Timeout para autenticação SSH.
SSH_AUTH_TIMEOUT=20

# Timeout para recebimento do banner SSH.
SSH_BANNER_TIMEOUT=30

# Quantidade de tentativas de conexão por credencial.
SSH_RETRIES=2

# Intervalo, em segundos, entre novas tentativas.
SSH_RETRY_DELAY=1.5


# ============================================================
# Timeout da execução remota
# ============================================================
# Tempo máximo, em segundos, para execução do Shell remoto.
REMOTE_COMMAND_TIMEOUT=180


# ============================================================
# Autenticação SSH adicional
# ============================================================

# Permite utilizar o SSH Agent da máquina local.
SSH_ALLOW_AGENT=false

# Permite procurar chaves SSH locais automaticamente.
SSH_LOOK_FOR_KEYS=false
```

