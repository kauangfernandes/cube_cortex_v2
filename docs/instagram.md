# Instagram

No Estúdio, escolha Instagram para pesquisar um `@handle`, ou cole a URL de perfil,
Reel, publicação ou live. A busca automática de `@handle` continua usando YouTube.
Vídeos recentes e lives dependem da disponibilidade dos extratores do yt-dlp e
das permissões do Instagram; perfis privados ou lives podem exigir cookies.

Em Publicações, o cartão do Instagram aceita IG User ID e access token de uma
conta profissional habilitada para publicação pela Meta. Os dados ficam em
`storage/credentials/instagram_token.json`; variáveis `IG_USER_ID` e
`IG_ACCESS_TOKEN` no `.env` também são aceitas. Cookies Netscape opcionais
podem ser colados no mesmo formulário e ficam em
`storage/credentials/instagram_cookies.txt`. Mantenha esses arquivos privados.
Desconectar remove o token salvo, mas preserva os cookies de captura.

O frame opcional de capa é informado em segundos e enviado à Graph API em
milissegundos. Sem token, Publicar Agora oferece um pacote ZIP com o vídeo e a
legenda para postagem manual; isso não marca o vídeo como publicado. O botão de
modo assistido também prepara o pacote e abre a pasta do vídeo. A publicação
remota depende das permissões, formato do vídeo e disponibilidade da API Meta.
