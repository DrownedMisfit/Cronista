"""Texto del teleprompter: carga de .txt, .md y .docx, limpieza de Markdown y conversión de la velocidad.

Módulo sin Qt: todo lo que hay aquí se puede probar sin ventana.
"""
from __future__ import annotations

import logging
import re
import xml.etree.ElementTree as ET
import zipfile
import zlib
from pathlib import Path

log = logging.getLogger(__name__)

SPEED_MIN = 1
SPEED_MAX = 30
FONT_MIN = 20
FONT_MAX = 200
MARGIN_MIN = 0
MARGIN_MAX = 30
SPACING_MIN = 0                 # % extra entre letras
SPACING_MAX = 50
SPACING_STEP = 5
SUPPORTED_EXTENSIONS = (".txt", ".md", ".docx")
GUIDE_FRACTION = 1 / 3          # altura de la línea de lectura, como fracción del alto de la vista
GUIDE_CENTER_FRACTION = 0.5     # ...con «Lectura al centro» (a la altura del objetivo de la cámara con el cristal)
ANGLE_MIN = -40                 # ángulo de visión (grados): + = miras la pantalla desde arriba, − = desde abajo
ANGLE_MAX = 40
VIEW_DISTANCE = 2.5             # distancia supuesta del ojo a la pantalla, en alturas de pantalla

LINE_SEPARATOR = chr(0x2028)    # salto dentro del párrafo: ocupa una posición, igual que el espacio al que sustituye
PHRASE_MIN_WORDS = 3            # tras coma o dos puntos, solo se corta si el trozo tiene ya estas palabras
PHRASE_MAX_CHARS = 60           # un trozo más largo se parte; la vista lo ajusta a lo que cabe en una línea
PHRASE_MIN_SIDE = 3             # al partir un trozo largo, palabras mínimas a cada lado…
LINE_INTRO_MIN_CHARS = 10       # una introducción que acaba en coma puede ir sola desde estas letras
PHRASE_MIN_SIDE_CHARS = 13      # …o una sola palabra larga («Sinceramente | nadie lo esperaba»)
LINE_COST = 1.0                 # cada línea de más (repartir en menos líneas se lee más seguido)
LINE_ORPHAN_COST = 4.0          # una línea de una o dos palabras cortas sueltas
LINE_BREATH_SCALE = 5.0         # línea más larga que PHRASE_BREATH_CHARS: +1 por cada 5 caracteres de más (29/11: pidió líneas más cortas)
LINE_FORCED_COST = 6.0          # corte sin un buen punto (solo si no cabe de otra forma)
LINE_GRAMMAR_NEVER_COST = 25.0  # corte que el análisis gramatical prohíbe: último recurso
LINE_LAST_RESORT_COST = 100.0   # corte tras «de», «que»…: solo si sin él la pantalla partiría la frase
LINE_SOFT_NEVER_COST = 40.0     # separar un nombre, una cifra o una locución: muy caro, pero mejor que lo anterior
PHRASE_BREATH_CHARS = 38        # con análisis gramatical, a partir de aquí sale a cuenta partir aunque quepa
PHRASE_CLAUSE_COST = 0.5        # coste máximo de un corte que no hace falta por espacio (entre oraciones)
_WORD = re.compile(r"\S+")
_CLOSERS = "\"'”’»)]*"
_OPENERS = "¿¡\"«“("
_ABBREVIATIONS = {"sr.", "sra.", "srta.", "dr.", "dra.", "ee.", "uu.", "vs.", "etc.", "ej.", "p.", "pág.", "núm."}
_CLAUSE_WORDS = {"pero", "porque", "aunque", "mientras", "cuando", "donde", "sino", "si", "que"}
_COORDINATORS = {"y", "e", "o", "u", "ni"}
_NUMEROS = set("""uno una dos tres cuatro cinco seis siete ocho nueve diez once doce trece catorce quince dieciséis
    diecisiete dieciocho diecinueve veinte veintiuno veintidós veintitrés veinticuatro veinticinco veintiséis veintisiete
    veintiocho veintinueve treinta cuarenta cincuenta sesenta setenta ochenta noventa cien ciento doscientos
    trescientos cuatrocientos quinientos seiscientos setecientos ochocientos novecientos mil millón millones billón
    billones medio media""".split())
_JUNTAS = {("una", "vez"), ("vez", "más"), ("ya", "no"), ("sin", "embargo"), ("por", "eso"), ("es", "decir"),
           ("o", "sea"), ("sobre", "todo"), ("a", "veces"), ("de", "hecho"), ("en", "cambio"), ("por", "lo"),
           ("lo", "menos"), ("al", "menos"), ("cada", "vez"), ("tal", "vez"), ("a", "pesar"), ("pesar", "de"),
           ("más", "o"), ("o", "menos"), ("por", "ciento")}
_JUNTAS |= {(adv, prep) for adv in ("delante", "detrás", "antes", "después", "cerca", "lejos", "encima", "debajo",
                                    "dentro", "fuera", "además", "acerca", "alrededor", "enfrente", "través")
            for prep in ("de", "del")}
_CUANTOS = {"muchos", "muchas", "pocos", "pocas", "varios", "varias", "algunos", "algunas", "ninguno", "ninguna",
            "uno", "una", "alguno", "alguna", "cada", "todos", "todas", "ambos", "ambas", "mayoría", "resto"}
_MESES = {"enero", "febrero", "marzo", "abril", "mayo", "junio", "julio", "agosto", "septiembre", "setiembre",
          "octubre", "noviembre", "diciembre"}
_TENER = {"tener", "tengo", "tienes", "tiene", "tenemos", "tienen", "tenía", "tenían", "tuvo", "tuvieron", "tendrá",
          "tendrán", "tendría", "tendrían", "tenga", "tengan"}
_PREPOSITIONS = {"para", "con", "sin", "por", "desde", "hasta", "en", "sobre", "según", "entre", "tras"}
# Palabras que necesitan a la siguiente: una línea nunca debe terminar en ellas.
_NEEDS_NEXT = {"el", "la", "los", "las", "un", "una", "unos", "unas", "lo", "al", "del", "de", "a", "en", "por",
               "para", "con", "sin", "y", "e", "o", "u", "ni", "que", "su", "sus", "mi", "mis", "tu", "tus", "se",
               "me", "te", "le", "les", "no", "muy", "más", "tan", "este", "esta", "ese", "esa", "pero", "porque",
               "es", "son", "era", "eran", "fue", "fueron", "hay", "hubo", "había", "quien", "quienes", "cuyo", "cuya", "casi", "donde", "cuando"}

_W_NS = "http://schemas.openxmlformats.org/wordprocessingml/2006/main"
_W_P = f"{{{_W_NS}}}p"
_W_R = f"{{{_W_NS}}}r"
_W_T = f"{{{_W_NS}}}t"
_W_TAB = f"{{{_W_NS}}}tab"
_W_BR = f"{{{_W_NS}}}br"
_W_CR = f"{{{_W_NS}}}cr"

# Markdown: las reglas se aplican en este orden (bloques primero, luego el texto de cada línea).
_FENCE = re.compile(r"^[ \t]*`{3,}.*$", re.MULTILINE)                 # vallas de código ```
_HR = re.compile(r"^[ \t]*(?:-{3,}|\*{3,})[ \t]*$", re.MULTILINE)      # --- o *** solos: línea vacía
_HEADING = re.compile(r"^[ \t]{0,3}#{1,6}[ \t]+", re.MULTILINE)       # # Título
_QUOTE = re.compile(r"^[ \t]{0,3}>[ \t]?", re.MULTILINE)              # > cita
_BULLET = re.compile(r"^([ \t]*)[-*+][ \t]+", re.MULTILINE)           # - * + viñeta → •
_IMAGE = re.compile(r"!\[[^\]]*\]\([^)]*\)")                          # ![alt](url) → nada
_LINK = re.compile(r"\[([^\]]+)\]\([^)]*\)")                          # [texto](url) → texto
_CODE = re.compile(r"`([^`\n]+)`")                                    # `código` → código
_BOLD_STAR = re.compile(r"\*\*(?=\S)(.+?)(?<=\S)\*\*")                # **negrita**
_BOLD_UNDER = re.compile(r"(?<!\w)__(?=\S)(.+?)(?<=\S)__(?!\w)")      # __negrita__
_ITALIC_STAR = re.compile(r"(?<![\w*])\*(?=\S)(.+?)(?<=\S)\*(?![\w*])")  # *cursiva*
_ITALIC_UNDER = re.compile(r"(?<!\w)_(?=\S)(.+?)(?<=\S)_(?!\w)")      # _cursiva_ (no nombre_archivo)


def clamp(value: float, lo: float, hi: float) -> float:
    """Limita value al intervalo [lo, hi]."""
    return max(lo, min(hi, value))


def speed_to_px_per_s(level: int, line_height_px: float) -> float:
    """Convierte el nivel de velocidad (1-30) en píxeles por segundo.

    Nivel 10 = un tercio de línea por segundo (ritmo de habla normal); nivel 30 = una línea por segundo.
    """
    lvl = clamp(level, SPEED_MIN, SPEED_MAX)
    return lvl * line_height_px / SPEED_MAX


def phrase_breaks(text: str, max_chars: int = PHRASE_MAX_CHARS,
                  costes: dict[int, float | None] | None = None, fits=None) -> str:
    """El mismo texto con saltos de línea entre frases, para leer en voz alta (pausas naturales para respirar).

    Cambia un espacio por un separador de línea (U+2028): la longitud no varía, así que las banderas y el modo
    Smart, que trabajan con posiciones en el texto, siguen valiendo. Dos pasos: primero se corta por la puntuación
    y luego, los trozos de más de max_chars caracteres (lo que cabe en una línea) se parten por su mejor punto.
    costes viene del análisis gramatical (gramatica.pause_costs); sin él se usan reglas con listas de palabras.
    fits(trozo, sangrada) → ¿cabe en una línea (con la sangría de continuación, si sangrada)? (la vista lo mide en píxeles con la letra real). Sin él se cuentan caracteres,
    que con letras anchas engañaba: el trozo «cabía» y luego la pantalla lo partía por donde podía («hay que |»).
    """
    letras = list(text)
    inicio_linea = 0
    for linea in text.split("\n"):
        palabras = list(_WORD.finditer(linea))
        cortes = _punctuation_cuts([p.group(0) for p in palabras])
        limites = [0, *cortes, len(palabras)]
        for a, b in zip(limites, limites[1:]):
            _split_long(palabras, a, b, max_chars, cortes, costes, inicio_linea, fits)
        for i in cortes:
            hueco = inicio_linea + palabras[i].start() - 1
            if letras[hueco] in " \t":
                letras[hueco] = LINE_SEPARATOR
        inicio_linea += len(linea) + 1
    return "".join(letras)


def _bare(palabra: str) -> str:
    """La palabra en minúsculas y sin signos alrededor."""
    return palabra.strip(_CLOSERS + _OPENERS + ",.;:!?…").lower()


def _punctuation_cuts(palabras: list[str]) -> list[int]:
    """Índices de las palabras que empiezan línea por la puntuación que las precede."""
    cortes: list[int] = []
    ultimo = 0
    comillas = 0                                  # comillas «…» abiertas: dentro de una cita o un título
    for k in range(len(palabras) - 1):
        comillas += palabras[k].count("«") + palabras[k].count("“") - palabras[k].count("»") - palabras[k].count("”")
        if comillas > 0 and palabras[k].rstrip(_CLOSERS).endswith(":") and any(
                "»" in p or "”" in p for p in palabras[k + 1:]):
            continue                              # «Mi Huerto: 2 % agua»: los dos puntos son del título
        if _phrase_ends(palabras, k, k - ultimo + 1):
            cortes.append(k + 1)
            ultimo = k + 1
    return cortes


def _phrase_ends(palabras: list[str], k: int, llevadas: int) -> bool:
    """¿Termina una frase tras la palabra k? llevadas cuenta las palabras del trozo actual."""
    limpia = palabras[k].rstrip(_CLOSERS)
    siguiente = palabras[k + 1]
    final = limpia[-1:]
    if final in ("!", "?", ";", "…") or limpia.endswith(".."):
        return llevadas >= 2
    if final == ".":
        if limpia.lower() in _ABBREVIATIONS or not (siguiente[0].isupper() or siguiente[0] in _OPENERS):
            return False
        return llevadas >= 2
    if final == ":":                              # «Rise of Iron: D-Day» (mayúscula a los dos lados) es un título
        return llevadas >= PHRASE_MIN_WORDS and not (limpia[0].isupper() and siguiente[0].isupper())
    if final == ",":
        return _comma_cuts(palabras, k, llevadas)
    return False


def _comma_cuts(palabras: list[str], k: int, llevadas: int) -> bool:
    if llevadas < PHRASE_MIN_WORDS or len(palabras) - 1 - k < 2 or _bare(palabras[k]) in _NEEDS_NEXT:
        return False
    if palabras[k + 1].rstrip(_CLOSERS).endswith(","):          # enumeración: «Ana, Lucas, Mara y Tomás»
        return False
    return _bare(palabras[k + 2]) not in _COORDINATORS          # «experiencia, confianza y hermandad»


def _es_nombre(palabra: str) -> bool:
    """Palabra con mayúscula (un nombre propio, una sigla)."""
    limpia = palabra.strip(_OPENERS + _CLOSERS + ",.;:!?…")
    return bool(limpia) and limpia[0].isupper()


def _es_nombre_tras(palabras: list, k: int, b: int) -> bool:
    """¿Tras «de la» / «de los» (o directamente) viene un nombre? («Organización Mundial de | la Salud»)"""
    for j in range(k, min(b, k + 2)):
        if _es_nombre(palabras[j].group(0)):
            return True
        if _bare(palabras[j].group(0)) not in ("la", "las", "los", "el"):
            return False
    return False


def _dentro_de_comillas(palabras: list, k: int) -> bool:
    """¿La palabra k está dentro de unas comillas «…» abiertas (una cita o un título)?"""
    abiertas = 0
    for p in palabras[:k + 1]:
        t = p.group(0)
        abiertas += t.count("«") + t.count("“") - t.count("»") - t.count("”")
    if abiertas <= 0:
        return False
    return any("»" in p.group(0) or "”" in p.group(0) for p in palabras[k + 1:])   # unas «« sin cerrar no cuentan


def _es_enumeracion(palabras: list, k: int) -> bool:
    """¿La coma tras la palabra k separa elementos de una lista («experiencia, confianza y hermandad»)?"""
    if k + 1 < len(palabras) and palabras[k + 1].group(0).rstrip(_CLOSERS).endswith(","):
        return True
    return k + 2 < len(palabras) and _bare(palabras[k + 2].group(0)) in _COORDINATORS


def _split_long(palabras: list, a: int, b: int, max_chars: int, cortes: list[int],
                costes: dict[int, float | None] | None = None, base: int = 0, fits=None) -> None:
    """Reparte el trozo [a, b) (entre dos signos de puntuación) en líneas: la combinación de cortes más barata.

    Cada línea tiene que caber. Cuesta: cada línea de más (menos líneas = se lee más seguido), lo malo de cada corte
    (análisis gramatical o reglas), una línea de una o dos palabras sueltas y, con análisis gramatical, una línea
    tan larga que no se dice de un tirón (ahí sale a cuenta cortar entre dos oraciones). Antes se partía por la
    mitad y se volvía a partir cada mitad: salían tres líneas donde cabían dos («Pues a menudo | hay que regarlas
    todas | de noche»)."""
    n = b - a
    if n < 2:
        return                                    # (también las líneas vacías: no tienen palabras)
    texto = palabras[a].string

    def cabe(i: int, j: int) -> bool:
        trozo = texto[palabras[i].start():palabras[j - 1].end()]
        # (la primera línea de un trozo nunca va sangrada; las demás pueden ir: la vista lo sabe con «sangrada»)
        sangrada = i > a and palabras[i - 1].group(0).rstrip(_CLOSERS)[-1:] not in ",;:)—–"
        return len(trozo) <= max_chars and (fits is None or fits(trozo, sangrada))

    def castigo_corte(i: int) -> float | None:
        """Lo malo de empezar línea en la palabra i. None = prohibido (solo se usa si no hay ningún reparto sin él)."""
        if _bare(palabras[i - 1].group(0)) in _NEEDS_NEXT:
            return None                           # nunca tras «de», «que», «la», «hay que»…
        anterior, siguiente = palabras[i - 1].group(0), palabras[i].group(0)
        izq, der = _bare(anterior), _bare(siguiente)
        tras = _bare(palabras[i + 1].group(0)) if i + 1 < b else ""
        if (izq, der) in _JUNTAS:
            return LINE_SOFT_NEVER_COST           # «una vez | más», «ya | no», «sin | embargo»…
        if izq in _CUANTOS and der in ("de", "del"):
            return LINE_SOFT_NEVER_COST                           # «muchos | de los vecinos»
        if i - 1 > 0 and _es_nombre(anterior) and _es_nombre(siguiente):
            return LINE_SOFT_NEVER_COST                           # «Asociación | Internacional»: un nombre de varias palabras
        if _es_nombre(anterior) and der in ("de", "del", "y", "e") and (_es_nombre(siguiente) or _es_nombre_tras(
                palabras, i + 1, b)):
            return LINE_SOFT_NEVER_COST                           # «Sociedad Botánica | de Valencia», «Lucas | y Ana»
        if (izq in _NUMEROS or any(ch.isdigit() for ch in anterior)) and der == "por" and tras == "ciento":
            return LINE_SOFT_NEVER_COST                           # «el doce | por ciento»
        if izq in _MESES and der == "de":
            return LINE_SOFT_NEVER_COST                           # «12 de marzo | de 2024»
        if any(ch.isdigit() for ch in anterior) and der == "de" and tras in _MESES:
            return LINE_SOFT_NEVER_COST                           # «12 | de marzo»
        if izq in ("millones", "millón", "mil", "billones", "billón") and der == "de":
            return LINE_FORCED_COST               # «doce mil millones | de litros»: mejor junto
        if _bare(anterior) in _NUMEROS and (_bare(siguiente) in _NUMEROS or (
                _bare(siguiente) == "y" and i + 1 < b and _bare(palabras[i + 1].group(0)) in _NUMEROS)):
            return LINE_SOFT_NEVER_COST                           # «doce mil | millones»: una cifra no se parte
        if _bare(anterior) in _TENER and _bare(siguiente) == "que":
            return LINE_SOFT_NEVER_COST                           # «tienen | que tomar»: va junto, como «hay que»
        if any(ch.isdigit() for ch in anterior) and siguiente[:1].isalpha() and siguiente[:1].islower():
            return LINE_GRAMMAR_NEVER_COST        # «37 | millones», «2 | por ciento»: el número va con lo que cuenta
        if anterior.endswith(":") and _dentro_de_comillas(palabras, i - 1):
            return LINE_GRAMMAR_NEVER_COST        # «Mi Huerto: | 2 % agua»: dentro de un título no se corta
        if anterior.endswith((")", "—", "–")) or siguiente.startswith(("(", "—", "–")):
            return 0.0                            # justo al cerrar o abrir un inciso (paréntesis, raya)
        if anterior.rstrip(_CLOSERS)[-1:] in ":;" or (anterior.rstrip(_CLOSERS).endswith(",")
                                                      and not _es_enumeracion(palabras, i - 1)):
            return 0.0                            # tras una coma o dos puntos que no cortaron solos («Y miren, |»)
        extra = 1.5 if _dentro_de_comillas(palabras, i - 1) else 0.0   # «El señor | de los anillos»: mejor entero
        posicion = base + palabras[i].start()
        if costes is not None and posicion in costes:
            castigo = costes[posicion]
            # el análisis dice que ahí no se para nadie («hay | que», «hubo quien | comentó»): solo si no queda otra
            return LINE_GRAMMAR_NEVER_COST if castigo is None else castigo + extra
        castigo = _split_penalty(palabras, i, b)
        return LINE_FORCED_COST if castigo is None else castigo + extra

    def castigo_linea(i: int, j: int) -> float:
        largo = palabras[j - 1].end() - palabras[i].start()
        extra = 0.0
        termina_en_pausa = palabras[j - 1].group(0).rstrip(_CLOSERS)[-1:] in ",:;"
        valida = _cola_valida(palabras, i, j) if j == b and i > a else _lado_valido(palabras, i, j)
        if termina_en_pausa and largo >= LINE_INTRO_MIN_CHARS and j < b:
            valida = True                                   # «Curiosamente,», «Desde 2010,», «Ana Ruiz,» sí van solas
        if j - i < n and not valida:
            # «de noche.» suelta al final cuesta mucho; «Para él,» o «Y bueno,» solos al principio, la mitad
            extra += LINE_ORPHAN_COST / 2 if (termina_en_pausa and i == a) else LINE_ORPHAN_COST
        if costes is not None and largo > PHRASE_BREATH_CHARS:
            extra += (largo - PHRASE_BREATH_CHARS) / LINE_BREATH_SCALE
        return LINE_COST + extra

    infinito = float("inf")
    castigos = {i: castigo_corte(i) for i in range(a + 1, b)}

    def repartir(permitir_prohibidos: bool) -> list[tuple[float, int]]:
        # mejor[j] = (coste de repartir [a, a+j), dónde empieza la última línea)
        mejor: list[tuple[float, int]] = [(0.0, -1)] + [(infinito, -1)] * n
        for j in range(1, n + 1):
            for i in range(j - 1, -1, -1):
                if mejor[i][0] == infinito:
                    continue
                castigo = castigos[a + i] if i > 0 else 0.0
                if castigo is None:
                    if not permitir_prohibidos:
                        continue
                    castigo = LINE_LAST_RESORT_COST
                if j - i > 1 and not cabe(a + i, a + j):
                    break                         # más atrás aún cabe menos (una palabra sola sí vale: desborda)
                coste = mejor[i][0] + castigo_linea(a + i, a + j) + castigo
                if coste < mejor[j][0]:
                    mejor[j] = (coste, i)
        return mejor

    mejor = repartir(False)
    if mejor[n][0] == infinito:
        mejor = repartir(True)                    # sin un reparto limpio: el menos malo, nunca el de la pantalla
    if mejor[n][0] == infinito:
        return
    j = n
    while j > 0:
        i = mejor[j][1]
        if i > 0:
            cortes.append(a + i)
        j = i
    cortes.sort()


def _lado_valido(palabras: list, a: int, b: int) -> bool:
    """¿El trozo [a, b) puede ir solo en una línea? Tres palabras o más, o pocas pero largas («Simplemente digo»)."""
    if b - a >= PHRASE_MIN_SIDE:
        return True
    return palabras[b - 1].end() - palabras[a].start() >= PHRASE_MIN_SIDE_CHARS


def _cola_valida(palabras: list, a: int, b: int) -> bool:
    """La última línea de una frase: dos palabras sueltas al final («que querían.») se ven colgando aunque sumen
    muchas letras; solo vale una sola palabra larga."""
    if b - a >= PHRASE_MIN_SIDE:
        return True
    return b - a == 1 and palabras[a].end() - palabras[a].start() >= PHRASE_MIN_SIDE_CHARS


def _corte_de_emergencia(palabras: list, a: int, b: int) -> int | None:
    """No hay un buen punto y no cabe: el corte menos malo cerca del medio que no deje la línea en «de», «que», «la»…"""
    candidatos = [i for i in range(a + 1, b) if _bare(palabras[i - 1].group(0)) not in _NEEDS_NEXT]
    if not candidatos:
        return None
    return min(candidatos, key=lambda i: abs((i - a) - (b - a) / 2))


def _split_penalty(palabras: list, i: int, b: int) -> float | None:
    """Lo malo que es empezar línea en la palabra i (None = no se puede): conjunción, coordinación o preposición."""
    if _bare(palabras[i - 1].group(0)) in _NEEDS_NEXT:
        return None
    palabra = _bare(palabras[i].group(0))
    if palabra in _CLAUSE_WORDS:
        return 0.0
    if palabra in _COORDINATORS:
        if i + 1 < b and palabras[i + 1].group(0)[0].isupper():      # «Lucas y Ana», «Iron 4 y Iron 5»
            return None
        return 0.5
    if palabra in _PREPOSITIONS:
        return 3.0
    return None


def load_text(path: str | Path) -> str:
    """Lee un archivo .txt, .md o .docx y devuelve su texto listo para mostrar.

    Lanza ValueError si el formato no se admite o el .docx está dañado, y OSError si no se puede leer.
    """
    p = Path(path)
    ext = p.suffix.lower()
    if ext not in SUPPORTED_EXTENSIONS:
        raise ValueError(f"Formato no admitido: «{p.suffix or 'sin extensión'}». Usa .txt, .md o .docx.")
    if ext == ".docx":
        raw = _read_docx(p)
    else:
        raw = _decode(p.read_bytes())
        if ext == ".md":
            raw = strip_markdown(raw)
    return _normalize(raw)


def strip_markdown(text: str) -> str:
    """Quita la sintaxis de Markdown que no tiene sentido leída en voz alta. El resto del texto no se toca."""
    t = text.replace("\r\n", "\n").replace("\r", "\n")
    t = _FENCE.sub("", t)
    t = _HR.sub("", t)
    t = _HEADING.sub("", t)
    t = _QUOTE.sub("", t)
    t = _BULLET.sub(r"\1• ", t)
    t = _IMAGE.sub("", t)
    t = _LINK.sub(r"\1", t)
    t = _CODE.sub(r"\1", t)
    t = _BOLD_STAR.sub(r"\1", t)
    t = _BOLD_UNDER.sub(r"\1", t)
    t = _ITALIC_STAR.sub(r"\1", t)
    t = _ITALIC_UNDER.sub(r"\1", t)
    return t


def _decode(raw: bytes) -> str:
    """UTF-8 (con o sin BOM); si no es UTF-8 válido, Windows cp1252 (lo que suele salir del Bloc de notas)."""
    try:
        return raw.decode("utf-8-sig")
    except UnicodeDecodeError:
        log.info("El texto no es UTF-8; se lee como cp1252")
        return raw.decode("cp1252", errors="replace")


def _read_docx(path: Path) -> str:
    """Extrae el texto de word/document.xml: un párrafo por línea, pestañas y saltos de línea respetados."""
    try:
        with zipfile.ZipFile(path) as zf:
            xml_data = zf.read("word/document.xml")
        root = ET.fromstring(xml_data)
    except (zipfile.BadZipFile, KeyError, ET.ParseError, zlib.error) as exc:
        log.warning("Documento de Word no válido: %s (%s)", path, exc)
        raise ValueError(f"El archivo «{path.name}» está dañado o no es un documento de Word válido.") from exc

    parrafos: list[str] = []
    for parrafo in root.iter(_W_P):
        partes: list[str] = []
        # Solo los w:r (carreras de texto) contienen w:t, w:tab, w:br: así no se cuentan las pestañas
        # de definición (w:pPr/w:tabs/w:tab) como si fueran tabuladores escritos.
        for run in parrafo.iter(_W_R):
            for hijo in run:
                if hijo.tag == _W_T:
                    partes.append(hijo.text or "")
                elif hijo.tag == _W_TAB:
                    partes.append("\t")
                elif hijo.tag in (_W_BR, _W_CR):
                    partes.append("\n")
        parrafos.append("".join(partes))
    return "\n".join(parrafos)


def _normalize(text: str) -> str:
    """Finales de línea «\\n» y sin espacios ni saltos sobrantes al final del texto."""
    return text.replace("\r\n", "\n").replace("\r", "\n").rstrip()
