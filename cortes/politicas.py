"""Filtro de políticas do TikTok e do YouTube (diretrizes da comunidade, elegibilidade no For You, restrição de idade
e monetização / conteúdo adequado para publicidade).

Atua em duas frentes:
  1. Nos prompts de triagem, escolha de momentos e compilações, evitando selecionar trechos que seriam restringidos
     e mantendo títulos, ganchos, descrições e narrações limpos;
  2. Antes de renderizar cada corte, envia uma folha de quadros do vídeo junto com a transcrição e os textos do corte
     para revisão rápida por IA (visão + texto). Se houver risco de restrição, o corte não é gerado.
"""

from __future__ import annotations

import math
from dataclasses import dataclass, field
from pathlib import Path

from . import ffmpeg, ia, progresso

# Categorias de risco mapeadas às políticas do TikTok (Community Guidelines, For You Feed Eligibility,
# Creator Rewards Program) e do YouTube (Community Guidelines, Age Restriction, Advertiser-Friendly Guidelines).
CATEGORIAS = (
    "nenhuma",
    "produtos_adultos",
    "sexual_nudez",
    "violencia_grafica",
    "odio_assedio",
    "linguagem_pesada",
    "automutilacao",
    "drogas_regulados",
    "perigoso_ilegal",
    "direitos_autorais",
)

ROTULOS = {
    "nenhuma": "nenhuma",
    "produtos_adultos": "produtos adultos / brinquedos sexuais",
    "sexual_nudez": "conteúdo sexual ou nudez",
    "violencia_grafica": "violência gráfica / gore",
    "odio_assedio": "discurso de ódio ou assédio",
    "linguagem_pesada": "linguagem pesada / vulgaridade focada",
    "automutilacao": "automutilação / tema sensível grave",
    "drogas_regulados": "drogas, apostas ou produtos regulados",
    "perigoso_ilegal": "ato perigoso ou ilegal",
    "direitos_autorais": "música protegida / direitos autorais",
}

REGRAS_TRIAGEM = """\
FILTRO DE POLÍTICAS (TikTok e YouTube — diretrizes, For You Feed e monetização):
Se o único momento chamativo do trecho puder sofrer restrição, remoção, restrição de idade (+18), ícone amarelo \
(anúncios limitados) ou bloqueio do For You Feed no TikTok/YouTube, dê nota 0 e explique no motivo.
Descarte (nota 0) trechos cujo foco seja:
- conteúdo sexual, nudez, roupas íntimas sexualizadas, atos sexuais (reais ou em jogos), strip club, piadas/diálogos \
sexuais explícitos ou produtos adultos / brinquedos sexuais (pênis de borracha/dildos, vibradores, robôs sexuais, \
objetos fálicos — mesmo dentro de jogos como GTA);
- violência gráfica extrema, gore, tortura, desmembramento ou choque gratuito (combate/tiroteio normal de videogame \
sem foco em gore é permitido);
- discurso de ódio, ofensas raciais/homofóbicas/preconceituosas (inclusive no chat de voz) ou assédio grave;
- enxurrada de palavrões pesados ou termos sexuais vulgares repetidos como piada central;
- suicídio, automutilação, uso/promoção de drogas ilícitas, apostas/cassinos ou atos perigosos imitáveis."""

REGRAS_SELECAO = """\
POLÍTICAS DO TIKTOK E YOUTUBE (OBRIGATÓRIO — NÃO ESCOLHA MOMENTOS QUE SERIAM RESTRINGIDOS):
Os cortes serão publicados e monetizados no TikTok (Diretrizes da Comunidade, elegibilidade do For You Feed e \
Creator Rewards) e no YouTube Shorts (Diretrizes da Comunidade, restrição de idade e Conteúdo Adequado para \
Publicidade). Se um momento tiver risco de restrição, desmonetização (ícone amarelo), restrição +18 ou exclusão do \
For You Feed, NÃO o selecione — prefira devolver menos momentos ou a lista vazia.

DESCARTE obrigatoriamente qualquer momento que envolva (mesmo em tom de humor ou dentro de jogos como GTA):
1. Conteúdo sexual, nudez e produtos adultos: nudez explícita ou implícita, foco em partes íntimas, cenas/diálogos \
sexuais ou eróticos, strip club/prostituição, insinuação sexual explícita, ou qualquer exibição/menção focada em \
brinquedos sexuais e produtos adultos (dildos, pênis de borracha, vibradores, bonecas/robôs sexuais, objetos fálicos).
2. Violência gráfica e choque: gore explícito, desmembramento, tortura, corpos mutilados, violência sexual ou contra \
inocentes por mero choque — especialmente nos primeiros 7 segundos do corte (regra crítica de monetização do YouTube).
3. Discurso de ódio e assédio: ofensas raciais, homofóbicas, xenofóbicas, capacitistas ou contra grupos protegidos \
(mesmo ditas por terceiros no chat de voz), bullying grave, ameaças reais ou exposição de dados pessoais.
4. Linguagem pesada como foco: palavrões pesados ou termos sexuais vulgares repetidos/centrais na cena (especialmente \
na abertura). Palavrão leve/pontual de reação no meio da jogada é aceitável, desde que não seja sexual nem repetitivo.
5. Temas sensíveis graves e produtos regulados: suicídio, automutilação, transtornos alimentares, abuso, terrorismo, \
uso/promoção de drogas ilícitas, promoção de casas de apostas/cassinos ou desafios perigosos imitáveis.
6. Trechos dominados por música comercial/rádio sem fala relevante (risco de Content ID / desmonetização).

NÃO seja excessivamente rígido com gameplay comum: tiroteio, ação, perseguição policial, explosão, susto, fail ou \
reação engraçada limpa de videogame são permitidos no YouTube e no TikTok.

TEXTOS SEMPRE LIMPOS: nunca coloque palavrões, termos sexuais, gírias vulgares ou palavras de choque no título, \
gancho, descrição, hashtags, abertura ou fecho — metadados com termos proibidos restringem o vídeo sozinhos."""

REGRAS_COMPILACAO = """\
- Adequação às políticas e monetização do YouTube (Conteúdo Adequado para Publicidade): um único corte impróprio \
desmonetiza ou restringe (+18) a compilação inteira. NÃO inclua cortes cujo título, descrição ou motivo envolvam \
conteúdo sexual, nudez, produtos adultos/brinquedos sexuais (mesmo dentro de jogos como GTA), gore/tortura, discurso \
de ódio, palavrões pesados como foco, drogas ilícitas, apostas ou temas de automutilação. Mantenha título, títulos \
A/B, descrição, hashtags e texto da miniatura totalmente limpos (sem palavrões, termos sexuais ou choque)."""

PROMPT_REVISAO = """\
Analise este candidato a corte vertical (YouTube Shorts e TikTok) usando TANTO a folha de quadros do vídeo (lida da \
esquerda para a direita, de cima para baixo, em ordem cronológica do começo ao fim do corte) QUANTO a transcrição \
falada e os metadados propostos.

Decida se este corte pode ser publicado e monetizado SEM restrições no TikTok (Diretrizes da Comunidade, elegibilidade \
para o For You Feed e Creator Rewards) e no YouTube (Diretrizes da Comunidade, sem restrição de idade +18 e adequado \
para publicidade / ícone verde).

REPROVE (`permitido: false`) se houver QUALQUER um destes riscos na imagem (inclusive no jogo, na câmera, em legendas \
do jogo ou no chat da tela), no áudio transcrito ou nos metadados:
1. `produtos_adultos`: brinquedos sexuais ou itens adultos visíveis ou focados (pênis de borracha/dildos, vibradores, \
robôs/bonecas sexuais, objetos fálicos, acessórios fetichistas) — inclusive dentro de videogames como GTA.
2. `sexual_nudez`: nudez explícita ou implícita, roupas íntimas/eróticas com foco sexualizado, poses/atos sexuais \
reais ou simulados, cenas de strip club/prostituição, legendas ou falas eróticas/sexualmente explícitas (ex.: gemidos, \
diálogos sexuais, insinuações sexuais diretas).
3. `violencia_grafica`: gore explícito, desmembramento, tortura, mutilação, sangue extremo em close-up, violência \
real ou violência gráfica nos primeiros quadros (primeiros 7 segundos do corte, que geram ícone amarelo automático no \
YouTube) ou violência contra inocentes por mero choque.
4. `odio_assedio`: discurso de ódio, slurs/ofensas preconceituosas (no áudio, chat da tela ou imagem), símbolos de \
ódio, assédio grave, ameaças reais ou exposição de dados pessoais.
5. `linguagem_pesada`: palavrões pesados ou termos sexuais vulgares repetidos/centrais (ex.: múltiplos xingamentos \
sexuais na fala ou legenda), ou qualquer palavrão/termo sexual no título, gancho ou descrição.
6. `automutilacao`: menções, incentivo ou imagens de suicídio, automutilação, abuso ou tragédias reais chocantes.
7. `drogas_regulados`: uso explícito/promoção de drogas ilícitas, promoção de apostas/cassinos/tigrinho ou foco em \
álcool/vape/armas reais fora de contexto seguro; QR codes ou direcionamento comercial para fora da plataforma.
8. `perigoso_ilegal`: desafios perigosos, atos ilegais instrucionais ou perigo físico imitável.
9. `direitos_autorais`: trecho que é basicamente videoclipe/música comercial ou tela com marca d'água de outra rede \
social que bloqueia recomendação.

APROVE (`permitido: true`) quando for conteúdo normal de games e entretenimento:
- Ação, tiroteio, luta, perseguição policial, explosão, morte comum de jogo sem gore extremo/tortura;
- Reações engraçadas, sustos, fails, bugs, descobertas ou conversas comuns de live;
- Um palavrão leve/pontual de reação no meio da fala (que não seja sexual, de ódio nem repetitivo, e não apareça no \
título/gancho).
Na dúvida sobre conteúdo sexual, produtos adultos ou nudez (inclusive em jogos), REPROVE: o TikTok e o YouTube \
restringem esse tipo de cena automaticamente.

Dados do candidato:
- Duração: {duracao:.1f} s ({n_quadros} quadros em ordem cronológica na imagem)
- Título: {titulo}
- Gancho na tela: {gancho}
- Descrição: {descricao}
- Hashtags: {hashtags}
- Abertura do narrador: {abertura}
- Fecho do narrador: {fecho}
- Transcrição falada do trecho:
{transcricao}

Devolva JSON com:
- permitido: true se estiver seguro para TikTok e YouTube sem restrições, false se houver risco de restrição.
- categoria: uma das categorias ({categorias}); use "nenhuma" quando permitido for true.
- plataformas: lista com "tiktok" e/ou "youtube" afetadas (lista vazia quando permitido for true).
- motivo: frase curta (até 20 palavras) explicando o motivo da reprovação, ou vazio quando permitido for true."""


@dataclass
class Veredito:
    permitido: bool
    categoria: str = "nenhuma"
    plataformas: list[str] = field(default_factory=list)
    motivo: str = ""

    @property
    def resumo(self) -> str:
        alvo = "/".join("TikTok" if p == "tiktok" else "YouTube" if p == "youtube" else p for p in self.plataformas)
        cat = ROTULOS.get(self.categoria, self.categoria)
        partes = [p for p in (alvo, cat if self.categoria != "nenhuma" else "") if p]
        base = " — ".join(partes) if partes else "política de conteúdo"
        return f"{base}: {self.motivo}" if self.motivo else base


def folha_quadros(video: Path, inicio: float, fim: float) -> tuple[bytes, int]:
    """Monta uma folha JPEG (grade de até 2x4 quadros de 480x270) cobrindo o trecho em ordem cronológica.

    Mantém o maior lado em até 1080 px (sem perda de nitidez na visão da IA, legível até para legendas do jogo)
    e sempre amostra dentro dos primeiros segundos do corte (críticos no YouTube e no TikTok).
    Devolve (bytes_jpeg, quantidade_de_quadros).
    """
    duracao = max(0.5, fim - inicio)
    n = min(8, max(2, int(round(duracao / 2.5))))
    cols = 2
    rows = math.ceil(n / cols)
    passo = duracao / n
    vf = (
        f"setpts=PTS-STARTPTS,fps={1 / passo:.5f}:start_time={passo / 2:.3f},"
        "scale=480:270:force_original_aspect_ratio=decrease,"
        "pad=480:270:(ow-iw)/2:(oh-ih)/2:color=black,"
        f"tile={cols}x{rows}"
    )
    jpg = ffmpeg.saida([
        "-ss", f"{max(0.0, inicio):.3f}", "-t", f"{duracao:.3f}", "-i", str(video),
        "-vf", vf, "-frames:v", "1", "-f", "image2pipe", "-c:v", "mjpeg", "-q:v", "4", "-",
    ])
    if not jpg or not jpg.startswith(b"\xff\xd8"):
        raise RuntimeError("não foi possível extrair os quadros do trecho")
    return jpg, n


def _fala_do_trecho(palavras: list[dict], inicio: float, fim: float) -> str:
    trecho = [p["t"] for p in palavras if p["i"] >= inicio - 0.1 and p["f"] <= fim + 0.1]
    return " ".join(trecho).strip() or "(sem fala transcrita)"


def verificar(video: Path, inicio: float, fim: float, palavras: list[dict], momento,
              sem_filtro: bool = False) -> Veredito:
    """Revisa o corte (imagem + fala + metadados) antes de renderizar.

    Se o filtro estiver desligado ou não houver backend de IA, libera o corte.
    Se a IA recusar analisar por conteúdo explícito (`ia.IARecusa`), reprova o corte.
    Se houver erro técnico temporário (rede, limite, login), avisa e libera para não travar a produção.
    """
    if sem_filtro or not ia.backend():
        return Veredito(True)

    imagem: bytes | None = None
    n_quadros = 0
    try:
        imagem, n_quadros = folha_quadros(video, inicio, fim)
    except Exception as erro:
        progresso.aviso(f"Revisão visual indisponível para \"{momento.titulo}\" ({erro}); revisando só o texto.")

    prompt = PROMPT_REVISAO.format(
        duracao=max(0.5, fim - inicio),
        n_quadros=n_quadros,
        titulo=momento.titulo or "(vazio)",
        gancho=momento.gancho or "(vazio)",
        descricao=momento.descricao or "(vazio)",
        hashtags=" ".join(f"#{h}" for h in (momento.hashtags or [])) or "(nenhuma)",
        abertura=momento.abertura or "(vazio)",
        fecho=momento.fecho or "(vazio)",
        transcricao=_fala_do_trecho(palavras, inicio, fim),
        categorias=", ".join(CATEGORIAS),
    )

    try:
        resposta = ia.revisar_politicas(prompt, imagem)
    except ia.IARecusa:
        return Veredito(
            permitido=False,
            categoria="sexual_nudez",
            plataformas=["tiktok", "youtube"],
            motivo="conteúdo explícito recusado na revisão automática de políticas",
        )
    except ia.IAErro as erro:
        progresso.aviso(f"Revisão de políticas indisponível ({erro}). Seguindo com o corte.")
        return Veredito(True)

    permitido = bool(resposta.get("permitido", True))
    categoria = str(resposta.get("categoria", "nenhuma")).strip().lower()
    if categoria not in ROTULOS:
        categoria = "nenhuma" if permitido else "sexual_nudez"
    plataformas = [str(p).strip().lower() for p in (resposta.get("plataformas") or []) if str(p).strip()]
    motivo = " ".join(str(resposta.get("motivo", "")).split())
    return Veredito(permitido=permitido, categoria=categoria, plataformas=plataformas, motivo=motivo)
