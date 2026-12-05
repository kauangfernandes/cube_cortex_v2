# OpenReel local

O build web do OpenReel não acompanha o projeto. Para habilitá-lo, coloque seu
`index.html` e os respectivos assets em `app/static/vendor/openreel/`, com a
base do build configurada como `/static/vendor/openreel/`. Sem esse arquivo, o
editor FFmpeg continua disponível.

A integração foi baseada no código web do OpenReel em
[`b8f00fd2`](https://github.com/Augani/openreel-video/tree/b8f00fd2f1aa3b40baaf5730eb34ca7ca1cd396f):
ela envia o arquivo por `drop` à timeline e captura downloads MP4/WebM gerados
como URLs `blob:`. No diálogo de exportação, escolha a opção de download.
Mudanças nos controles ou no mecanismo de exportação do OpenReel podem exigir
adaptação; teste o build concreto antes de usá-lo em produção.

Ao publicar no TikTok, o vídeo é transcodificado com FFmpeg para MP4 H.264
`yuv420p` com `faststart` e áudio AAC quando há áudio. O FFmpeg precisa estar no
PATH; arquivos menores que 10 KiB ou que não possam ser transcodificados são
rejeitados antes de iniciar o upload. O MP4 temporário é removido após o envio.

O modo Gameplay renderiza uma composição temporária 9:16 antes da importação,
sem substituir o vídeo salvo. O resultado final só é salvo após a exportação.
No Estúdio, selecione Gameplay em Controle Manual e ajuste as áreas sobre o
frame atual. "Usar na captura" aplica as áreas ao corte manual; "Salvar Preset
do Canal" também ativa esse layout nas capturas automáticas. É possível
desativar o preset automático no mesmo controle. A seleção do frame exige
FFmpeg e yt-dlp disponíveis.

O original permanece em `storage/clips_raw/`, com sua proporção original. A
composição vertical é gerada em segundo plano em `storage/clips_edited/`, com
o estado ou a falha exibidos no clipe. Quando a autoedição na captura está
ativa, ela usa as mesmas áreas. Em Clips, "Ajustar e gerar Gameplay" permite
refazer a composição a partir do original.

Ao escolher uma sugestão de corte da análise, abre-se o editor FFmpeg com o
intervalo preenchido sobre o vídeo original; confirme e exporte para salvá-lo.
O OpenReel incorporado continua disponível para edição direta sem esse atalho.
Na análise individual ou em fila, a nota combina áudio (30%), fala (35%),
visual (20%) e chat (15%), redistribuindo os pesos dos sinais indisponíveis.
O perfil Lite não carrega OpenCV para essa pontuação; modelos Whisper seguem o
perfil ativo, e o Ollama local só é consultado se já houver modelo carregado
nos perfis superiores. O chat só contribui quando a coleta cobriu o intervalo
do clipe: são salvos agregados, não as mensagens. Clipes antigos sem esses
dados não recebem uma nota de chat. Os recortes são sugestões baseadas em
silêncio e devem ser conferidos antes da exportação.
Os cabeçalhos COOP/COEP são aplicados às rotas do build, mas isso, isoladamente,
não torna o iframe `crossOriginIsolated`: a página principal também precisa
estar isolada para recursos que exijam `SharedArrayBuffer`.
