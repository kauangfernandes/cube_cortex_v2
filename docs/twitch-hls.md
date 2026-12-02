# Lives da Twitch

Lives públicas da Twitch usam vídeo HLS com o hls.js incluído localmente.
O yt-dlp resolve a transmissão e mantém o resultado em cache por 60 segundos.
Playlists e segmentos passam pelo servidor local, pois o CDN pode recusar o
`Origin` do navegador. O proxy aceita apenas recursos HTTPS do CDN `ttvnw.net`.

O navegador precisa suportar HLS nativo ou Media Source Extensions com os
codecs da transmissão. Se o canal estiver offline ou o vídeo não puder ser
reproduzido, o player informa o erro e oferece um link para a Twitch. VODs
continuam usando o player incorporado da Twitch; o chat existente não muda.
