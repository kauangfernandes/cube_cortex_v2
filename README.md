# Cube Cortex v2

Estúdio local para buscar e acompanhar conteúdo, capturar momentos, analisá-los
com recursos de IA, editar clipes e preparar publicações para redes sociais.
O uso do estúdio não exige login; credenciais são opcionais e necessárias apenas
para os recursos de publicação que dependem das APIs das plataformas.

## Funcionalidades

- Busca e monitoramento de lives e vídeos do YouTube, Twitch, Kick e TikTok;
  URLs do Instagram também são reconhecidas. Consultas por `@handle` sem URL
  usam o YouTube. A disponibilidade depende das plataformas e do yt-dlp.
- Captura manual e automática, com os arquivos originais preservados em
  `storage/clips_raw/`. No estilo **Gameplay**, selecione visualmente áreas
  independentes para facecam e gameplay, salve um preset por canal e gere um
  derivado vertical em `storage/clips_edited/`. As áreas podem ser ajustadas e
  o derivado pode ser gerado novamente a partir do original.
- Pontuação de momentos a partir de sinais disponíveis de áudio, transcrição,
  vídeo e chat, com redistribuição dos pesos quando algum sinal não está
  disponível. A análise pode usar Ollama local como complemento opcional.
- Autoedição e editor de vídeo, além de estúdio visual de thumbnails baseado
  em Konva.js para textos, formas, imagens, camadas e formatos variados.
- Preparação e publicação para YouTube Shorts, TikTok e Instagram Reels. O
  Instagram também oferece modo assistido e integração com a Graph API; a
  publicação automática depende de credenciais, permissões e requisitos
  vigentes de cada plataforma.

## Arquitetura

```text
app/
  providers/    resolução de URLs e metadados das plataformas
  engines/      processamento de mídia e composição de gameplay
  publishers/   integrações de publicação
  services/     captura, monitoramento, análise e autoedição
  routes/       endpoints e páginas Flask
  templates/    interface HTML
  static/       JavaScript, estilos e bibliotecas da interface
storage/
  credentials/  credenciais e tokens locais, não versionados
  clips_raw/    arquivos originais capturados
  clips_edited/ versões editadas ou compostas
  temp_chunks/  segmentos temporários
  thumbnails/   imagens de capa
tests/          testes automatizados
run.py          inicialização do servidor Flask
config.py       caminhos e parâmetros locais
```

O SQLite em `storage/` persiste os dados do aplicativo, incluindo presets de
áreas por canal e os vínculos entre clipes originais e derivados. Pastas de
armazenamento são criadas automaticamente quando necessário.

## Pré-requisitos

- **Python 3.13 ou superior recomendado.** A suíte também foi executada em
  Python 3.12; isso não implica certificação de todas as versões ou plataformas.
- **FFmpeg e ffprobe** instalados e disponíveis no `PATH`.
- Acesso à internet para fontes e APIs externas. Os modelos de IA podem exigir
  download no primeiro uso.
- GPU NVIDIA com 8 GB ou mais de VRAM é opcional para cargas maiores; CPU
  também pode ser utilizada. Os perfis **Auto**, **Lite**, **Equilibrado** e
  **Ultra** ajustam o processamento; os modelos são carregados sob demanda e
  a disponibilidade de CUDA depende do ambiente.

As dependências em `requirements.txt` incluem Flask, yt-dlp, faster-whisper,
OpenCV headless, NumPy, psutil, requests, websocket-client, python-dotenv e
bibliotecas de autenticação do Google. O arquivo também inclui `cryptography`:
o servidor não a importa diretamente na inicialização, mas ela continua sendo
uma dependência declarada do projeto. Ollama é opcional e deve estar instalado
e executando localmente para seus recursos serem utilizados.

## Instalação e execução

No PowerShell do Windows:

```powershell
git clone https://github.com/kauangfernandes/cube_cortex_v2.git
Set-Location cube_cortex_v2
py -3.13 -m venv .venv
.\.venv\Scripts\Activate.ps1
python -m pip install -r requirements.txt
Copy-Item .env.example .env
python run.py
```

Abra `http://127.0.0.1:5000` no navegador. Edite `.env` somente se precisar
configurar a integração do Instagram ou o licenciamento; deixe os campos do
Instagram vazios caso não a utilize.
Em outros sistemas, crie o ambiente com `python3 -m venv .venv` e ative-o com
`source .venv/bin/activate`.

**Segurança:** o servidor inicia em HTTP, com depuração habilitada e escuta em
`0.0.0.0`, podendo ser acessível por outros dispositivos na rede. Não o exponha
à internet nem o utilize como servidor de produção.

### Executável Windows

Em Windows, crie e ative um ambiente virtual com as dependências do projeto e
instale o PyInstaller; depois execute o script na raiz:

```powershell
py -3.12 -m venv .venv
.\.venv\Scripts\Activate.ps1
python -m pip install -r requirements.txt pyinstaller
.\build_exe.ps1
```

Distribua a pasta inteira `dist\CubeCortexV2`, não apenas o arquivo
`CubeCortexV2.exe`. O diretório deve permitir escrita: o SQLite, os clipes e
as credenciais são armazenados em `storage\` ao lado do executável. O pacote
não inclui FFmpeg ou ffprobe; instale ambos no `PATH` do computador de destino.
Modelos de IA podem exigir download e a aceleração GPU depende do ambiente.

Se existir um `.env` na raiz durante o build, ele será incluído no pacote.
**Não distribua segredos, tokens ou credenciais:** remova-os antes de gerar
um pacote para terceiros. Um `.env` colocado ao lado do executável tem
prioridade sobre o arquivo incluído; variáveis de ambiente já definidas
continuam tendo prioridade. Para impedir a abertura automática do navegador,
defina `CUBE_CORTEX_NO_BROWSER=1` no ambiente ou nesse `.env`.

O executável usa HTTP, sem depuração nem recarregador, mas ainda escuta em
`0.0.0.0`; não o exponha à internet. A atualização por Git não funciona no
executável: instale um novo pacote preservando a pasta `storage\` e o `.env`
local. Para evitar sobrescrever dados, o script recusa gerar uma nova versão
se `dist\CubeCortexV2` já existir; mova ou renomeie o pacote anterior primeiro.

### Atualização pelo Git

Em uma cópia clonada com Git e remoto `origin` configurado, o estúdio verifica
atualizações em segundo plano e apresenta as novidades disponíveis. A verificação
é armazenada por cinco minutos; use **Atualizar** no cabeçalho para verificar
novamente. Uma versão dispensada permanece oculta até surgir outro commit ou
até a verificação manual.

**Atualizar Agora** exige acesso pela interface no próprio computador e uma
branch que possa avançar sem merge, sem alterações locais em arquivos
rastreados. O aplicativo usa `git pull --ff-only`, instala dependências apenas
se `requirements.txt` mudou e reinicia o servidor após responder à solicitação.
O remoto Git deve ser confiável: atualizar pode instalar e executar código dele.
Salve seu trabalho e encerre capturas, edições e publicações em andamento antes
de atualizar, pois o reinício as interrompe. Arquivos não rastreados também
podem impedir o pull se entrarem em conflito com os arquivos remotos.
Para permitir esse reinício controlado, o recarregador automático do Flask está
desativado: reinicie o servidor manualmente após alterações durante o desenvolvimento.

Se a instalação das dependências falhar depois do pull, o código já poderá ter
sido atualizado. No ambiente Python do aplicativo, execute
`python -m pip install -r requirements.txt` e reinicie o servidor manualmente.
Sem Git, remoto compatível ou conexão, a verificação automática não interrompe
o uso do estúdio.

### Licença vitalícia Pro

Captura, detecção de cortes, transcrição, visualização e exportação local
continuam gratuitas. Publicações e agendamento, editor e thumbnails, e análise
de chat exigem uma licença Pro. O Pix é gerado na interface pelo botão de plano.

Em `.env`, configure `LICENSE_API_URL` (padrão de produção no `.env.example`)
e cole em `LICENSE_SIGNING_SECRET` o mesmo segredo HMAC configurado no serviço
de licenciamento. Sem esse segredo, o aplicativo não inicia um pagamento,
pois não poderia validar a licença recebida. Nunca versione o `.env`.
O serviço deve estar configurado para assinar com HMAC-SHA256, não Ed25519.
Informe opcionalmente um e-mail no modal Pix para o pagamento. Se o campo estiver
vazio, será usado `LICENSE_PAYER_EMAIL` do `.env`, ou `pagador@cubecortex.app`
quando não configurado. Para usar seu próprio e-mail no pagamento, informe-o no
modal ou na configuração.
A API pode reutilizar um Pix pendente, preservando o e-mail original da cobrança.

A licença assinada fica em `storage/license.json`, vinculada ao MachineGuid do
Windows. Ela funciona offline enquanto sua assinatura e o hardware forem válidos;
uma revalidação em segundo plano ocorre ao consultar o plano, no máximo a cada
seis horas. O serviço atual consulta pagamentos por hardware, não por ID de
pagamento, e a chave existente só pode ser recuperada na máquina original.
Trocas de máquina ou reinstalações que alterem o MachineGuid exigem suporte
externo; não há transferência automática.

**Limitação de segurança:** HMAC usa o mesmo segredo para assinar e verificar.
Quem tiver acesso ao `.env` do cliente pode obter o segredo e forjar licenças,
inclusive de outros clientes. Para distribuição pública segura, migre o servidor
e o cliente para assinaturas assimétricas com chave privada somente no servidor.

### IA Local Opcional (Ollama)

O Ollama é **totalmente opcional**. Sem ele, o sistema continua funcionando e
usa análise heurística com áudio, transcrição e visão conforme os sinais, as
dependências e o perfil disponíveis. No perfil Lite, a pontuação visual não é
utilizada.

Para instalá-lo no Windows e baixar um modelo relativamente leve:

```powershell
winget install Ollama.Ollama
ollama pull llama3.2:3b
ollama run llama3.2:3b
```

Mantenha o serviço local ativo em `http://127.0.0.1:11434`; se ele ainda não
estiver em execução, inicie-o com `ollama serve`. O download sozinho não
carrega o modelo: o aplicativo consulta apenas um modelo já carregado. Use
`ollama ps` para conferir e volte a carregá-lo caso tenha sido descarregado.
Com a IA ativada, uma transcrição disponível e perfil diferente de Lite, o
primeiro modelo carregado pode complementar a análise do clipe.

**Configuração:** atualmente não existem variáveis no `.env` ou em `config.py`
para o endpoint ou modelo do Ollama. O endpoint `http://127.0.0.1:11434` está
fixado no código, e o modelo é escolhido entre os que já estão carregados;
alterar `.env` não muda esses valores.

## Credenciais opcionais

Use a aba **Publicações** para configurar as contas. Os arquivos locais ficam
em `storage/credentials/`, diretório ignorado pelo Git:

- YouTube: `client_secret.json`, obtido na configuração OAuth do Google.
  O fluxo de autorização salva `youtube_token.json` localmente.
- TikTok: `tiktok_credentials.json` para as credenciais do aplicativo;
  o fluxo salva `tiktok_token.json`. O callback OAuth configurado exige HTTPS
  em `cubecortex.local:5000`; a execução HTTP padrão, por si só, não atende
  a essa exigência.
- Instagram: a conexão pode salvar `instagram_token.json` localmente ou usar
  `IG_ACCESS_TOKEN` e `IG_USER_ID` no `.env`, com `IG_GRAPH_API_VERSION`
  opcional. A Graph API requer conta e permissões compatíveis.

Nunca compartilhe `.env`, tokens, cookies, certificados ou bancos locais.
O `.gitignore` não remove arquivos que já tenham sido rastreados ou apareçam
no histórico: revise o índice e os commits antes de publicar o repositório.

## Termos e apoio

Os termos de uso e a isenção de responsabilidade estão disponíveis no rodapé
do aplicativo e na página `/terms`. Para gerar um Pix do Cube Cortex Pro, é
necessário aceitar o aviso sobre a ausência de garantias e a contribuição de
apoio ao desenvolvimento, com desbloqueio vitalício e sem reembolso,
observados os direitos previstos na legislação aplicável.

## Testes

Com o ambiente virtual ativado, instale o executor de testes e execute a suíte:

```powershell
python -m pip install pytest
python -m pytest
```

Os testes JavaScript em `tests/` requerem Node.js e podem ser executados no
PowerShell com `node --test (Get-ChildItem tests\*.mjs | ForEach-Object { $_.FullName })`.
