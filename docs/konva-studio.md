# Estúdio de thumbnails

Se `app/static/vendor/polotno/index.html` estiver disponível, o modal usa o
Polotno Studio; caso contrário, usa o Konva Studio local descrito abaixo.
Erros de carregamento do build não acionam o fallback automaticamente.
O build do Polotno deve usar a base `/static/vendor/polotno/` e implementar
as mensagens `POLOTNO_READY`, `LOAD_CLIP_IMAGE`, `REQUEST_EXPORT_PNG` e
`POLOTNO_EXPORT_RESULT`. O bundle é instalado localmente e não é versionado.
Em modo com frame, confirme que a imagem apareceu antes de editar ou salvar.
O build pode depender de uma chave válida do Polotno e de serviços externos
para bibliotecas como fotos e templates; essas funções exigem configuração
e acesso de rede próprios do build.

Nos detalhes do clipe, escolha **Editar Thumbnail (com Frame)** para começar
com o frame atual ou **Criar Capa em Branco** para começar sem imagem.
Expanda o modal para usar o estúdio em tela cheia.

Use as ferramentas à esquerda para adicionar templates, textos, formas,
imagens e desenhos. Em **Mídia**, selecione um instante no vídeo e capture
um frame como camada. Dê dois cliques em um texto para editá-lo; Enter salva
e Shift+Enter adiciona uma linha. O painel à direita permite ajustar texto
ou filtros de imagem e gerenciar a ordem, visibilidade e bloqueio das camadas.
Delete remove a seleção, Ctrl+Z desfaz, Ctrl+Y refaz e as setas movem a
seleção (Shift move 10 unidades).

O seletor de proporção define a saída PNG: 1280×720, 1080×1920 ou 1080×1080.
**Salvar no Clipe** atualiza a capa do clipe; **Baixar PNG** apenas baixa o
arquivo. Presets são armazenados no navegador por canal, sujeitos ao espaço
disponível no armazenamento local. O frame de fundo atual não é incluído no
preset; imagens adicionadas como camadas são incluídas.
