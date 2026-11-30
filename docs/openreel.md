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

O modo Gameplay renderiza uma composição temporária 9:16 antes da importação,
sem substituir o vídeo salvo. O resultado final só é salvo após a exportação.
Os cabeçalhos COOP/COEP são aplicados às rotas do build, mas isso, isoladamente,
não torna o iframe `crossOriginIsolated`: a página principal também precisa
estar isolada para recursos que exijam `SharedArrayBuffer`.
