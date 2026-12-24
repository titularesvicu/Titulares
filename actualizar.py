"""Lee las fuentes de fuentes.json y escribe news.json (titulares) y estado.json (qué se pudo leer).
Solo usa la biblioteca estándar de Python. No redacta nada: guarda lo que publica cada medio."""
import concurrent.futures as cf, datetime as D, email.utils, gzip, html, http.client, json, os, re, sys, time, urllib.parse as up, urllib.request as ur
import xml.etree.ElementTree as ET

Z = D.timezone.utc
BOGOTA = D.timezone(D.timedelta(hours=-5))
AHORA = D.datetime.now(Z)
# Una edición va desde las 6:30 p. m. del día anterior.
CORTE = D.datetime.combine(AHORA.astimezone(BOGOTA).date() - D.timedelta(days=1), D.time(18, 30), BOGOTA)
OMITIR = re.compile(r'/(clasificados|edictos|contenido-especial|contenido-patrocinado|branded-content)/|voragine\.co/en/', re.I)
AGENTE = 'Mozilla/5.0 (compatible; TitularesPersonal/1.0; lector RSS personal)'

def bajar(url):
    try:
        return bajar_una(url)
    except (http.client.HTTPException, ConnectionError, TimeoutError):
        time.sleep(3)
        return bajar_una(url)

def bajar_una(url):
    if not url.startswith('https://'):
        raise ValueError('el enlace debe empezar por https://')
    p = ur.Request(url, headers={'User-Agent': AGENTE, 'Accept': 'application/rss+xml, application/atom+xml, application/xml, text/html;q=0.8, */*;q=0.5', 'Accept-Encoding': 'gzip', 'Accept-Language': 'es-CO,es;q=0.9'})
    with ur.urlopen(p, timeout=25) as r:
        b = r.read(12_000_000)
        if r.headers.get('Content-Encoding') == 'gzip' or b[:2] == b'\x1f\x8b':
            b = gzip.decompress(b)
        return b, r.geturl()

def limpio(s):
    s = re.sub(r'<(script|style)\b.*?</\1>', ' ', html.unescape(s or ''), flags=re.S | re.I)
    s = ' '.join(html.unescape(re.sub(r'<[^>]+>', ' ', s)).split())
    return re.sub(r' ([.,;:!?)»”])', r'\1', s)

def corto(s, n=160):
    s = re.sub(r'\s*(La entrada|The post) .*$', '', s)
    if len(s) <= n:
        return s
    return s[:n - 1].rsplit(' ', 1)[0].rstrip(' ,;:.–-') + '…'

def fecha(s):
    s = (s or '').strip()
    if not s:
        return None
    try:
        f = D.datetime.fromisoformat(s.replace('Z', '+00:00'))
    except ValueError:
        try:
            f = email.utils.parsedate_to_datetime(s)
        except (TypeError, ValueError):
            return None
    return (f if f.tzinfo else f.replace(tzinfo=BOGOTA)).astimezone(Z)

def nombre(e):
    return e.tag.rsplit('}', 1)[-1].lower() if isinstance(e.tag, str) else ''

def leer_xml(b):
    """Devuelve las notas de un RSS, RDF, Atom o mapa de noticias; None si no es ninguno."""
    try:
        raiz = ET.fromstring(b)
    except ET.ParseError:
        try:
            t = re.sub(r'&(?!#?\w+;)', '&amp;', re.sub(r'[\x00-\x08\x0b\x0c\x0e-\x1f]', '', b.decode('utf-8', 'replace')))
            raiz = ET.fromstring(re.sub(r'^\s*<\?xml[^>]*\?>', '', t.lstrip('\ufeff \n\r\t')))
        except ET.ParseError:
            return None
    if nombre(raiz) not in ('rss', 'rdf', 'feed', 'urlset'):
        return None
    notas = []
    for e in raiz.iter():
        if nombre(e) not in ('item', 'entry', 'url'):
            continue
        c = {}
        for h in e.iter():
            k = nombre(h)
            if k == 'link' and h.get('href') and h.get('rel', 'alternate') == 'alternate':
                c.setdefault('link', h.get('href'))
            elif h is not e and (h.text or '').strip():
                c.setdefault(k, h.text)
        f = fecha(c.get('pubdate') or c.get('published') or c.get('publication_date') or c.get('date') or c.get('updated'))
        u = (c.get('link') or c.get('loc') or '').strip().replace('http://', 'https://', 1)
        t = limpio(c.get('title'))
        if f and t and re.match(r'https://[^/\s]+/\S+$', u):
            notas.append({'t': t, 'at': f, 'u': u, 'd': limpio(c.get('description') or c.get('summary'))})
    return notas

def dato(texto, *claves):
    for m in re.finditer(r'<meta\b[^>]*>', texto, re.I):
        k = re.search(r'(?:property|name|itemprop)=["\']([^"\']+)', m[0], re.I)
        v = re.search(r'content=(?:"([^"]*)"|\'([^\']*)\')', m[0], re.I)
        if k and v and k[1].lower() in claves:
            return html.unescape(v[1] or v[2] or '').strip()
    return ''

def leer_articulo(u):
    t = bajar(u)[0].decode('utf-8', 'replace')
    j = re.search(r'"datePublished"\s*:\s*"([^"]+)"', t)
    f = fecha(dato(t, 'article:published_time', 'datepublished') or (j[1] if j else ''))
    titulo = re.sub(r'\s+[|]\s+[^|]+$', '', limpio(dato(t, 'og:title')))
    return {'t': titulo, 'at': f, 'u': u, 'd': limpio(dato(t, 'og:description', 'description'))} if f and titulo else None

def leer_portada(texto, base):
    """Para medios sin canal de noticias: abre los artículos enlazados en la portada y toma su titular y su hora."""
    sitio, enlaces = up.urlparse(base).netloc.removeprefix('www.'), []
    for h in re.findall(r'<a\b[^>]*?href=["\']([^"\'#?]+)', texto, re.I):
        u = up.urljoin(base, html.unescape(h.strip())).replace('http://', 'https://', 1)
        p = up.urlparse(u)
        if p.netloc.removeprefix('www.') == sitio and p.path.rstrip('/').rsplit('/', 1)[-1].count('-') >= 4 and not re.search(r'\s', u):
            enlaces.append(u)
    notas = []
    with cf.ThreadPoolExecutor(4) as ex:
        for t in [ex.submit(leer_articulo, u) for u in list(dict.fromkeys(enlaces))[:30]]:
            try:
                if t.result():
                    notas.append(t.result())
            except Exception:
                pass
    return notas

def leer(f):
    """Lee una fuente. Si el enlace es una página, busca en ella su canal de noticias."""
    b, final = bajar(f.get('feed') or f['url'])
    notas = leer_xml(b)
    if notas is not None:
        return notas, f.get('feed') or f['url']
    texto = b.decode('utf-8', 'replace')
    pruebas = []
    for m in re.finditer(r'<link\b[^>]*>', texto, re.I):
        if re.search(r'type=["\']application/(rss|atom)\+xml', m[0], re.I):
            h = re.search(r'href=["\']([^"\']+)', m[0], re.I)
            if h and 'comment' not in h[1].lower():
                pruebas.append(up.urljoin(final, html.unescape(h[1])))
    if 'youtube.com' in up.urlparse(final).netloc:
        c = re.search(r'"(?:externalId|channelId)":"(UC[\w-]{22})"', texto)
        if c:
            pruebas.append('https://www.youtube.com/feeds/videos.xml?channel_id=' + c[1])
    else:
        pruebas += [up.urljoin(final, x) for x in ('/sitemap-news.xml', '/news-sitemap.xml', '/feed/', '/rss.xml', '/arc/outboundfeeds/rss/?outputType=xml')]
    for u in dict.fromkeys(pruebas):
        try:
            notas = leer_xml(bajar(u)[0])
        except Exception:
            continue
        if notas:
            return notas, u
    if 'youtube.com' not in up.urlparse(final).netloc:
        notas = leer_portada(texto, final)
        if notas:
            return notas, f['url']
    raise ValueError('no encontré un canal de noticias en esa página')

def agregar(fuentes, enlace):
    enlace = enlace.strip()
    if re.fullmatch(r'@[\w.-]+', enlace):
        enlace = 'https://www.youtube.com/' + enlace
    if not re.match(r'https?://', enlace):
        enlace = 'https://' + enlace
    enlace = enlace.replace('http://', 'https://', 1)
    if not re.fullmatch(r'https://[\w-]+(\.[\w-]+)+(:443)?(/\S*)?', enlace):
        raise ValueError('eso no es un enlace válido')
    if any(f['url'].rstrip('/') == enlace.rstrip('/') for f in fuentes):
        raise ValueError('esa fuente ya estaba en la lista')
    f = {'url': enlace}
    _, f['feed'] = leer(f)
    b = bajar(f['feed'])[0].decode('utf-8', 'replace')
    t = re.search(r'<title[^>]*>(.*?)</title>', b, re.S)
    titulo = limpio(re.sub(r'<!\[CDATA\[|\]\]>', '', t[1])) if t and '<urlset' not in b[:2000] else ''
    base = (re.split(r'\s+[|–—-]\s+', titulo)[0] or up.urlparse(enlace).netloc.removeprefix('www.'))[:40]
    n, i = base, 2
    while any(x['nombre'] == n for x in fuentes):
        n, i = f'{base} {i}', i + 1
    fuentes.append({'nombre': n, **f})
    return n

def abrir(ruta, vacio):
    try:
        with open(ruta, encoding='utf-8') as a:
            return json.load(a)
    except (OSError, ValueError):
        return vacio

def guardar(ruta, x):
    with open(ruta, 'w', encoding='utf-8') as a:
        a.write('[\n' + ',\n'.join(json.dumps(n, ensure_ascii=False) for n in x) + '\n]\n' if isinstance(x, list) else json.dumps(x, ensure_ascii=False, indent=1) + '\n')

def main():
    fuentes = abrir('fuentes.json', [])
    if not fuentes:
        sys.exit('fuentes.json está vacío o dañado')
    nueva = os.environ.get('FUENTE_NUEVA', '').strip()
    if nueva:
        try:
            mensaje = f'Lista: agregué «{agregar(fuentes, nueva)}». Aparecerá en la app en unos minutos.'
            guardar('fuentes.json', fuentes)
        except Exception as e:
            mensaje = f'No pude agregarla: {e}.'
        print(mensaje)
        with open('/tmp/respuesta.txt', 'w', encoding='utf-8') as a:
            a.write(mensaje)
    # "solo" (opcional en fuentes.json): únicamente entran los enlaces que contengan ese texto, por ejemplo /shorts/.
    solo = {f['nombre']: f.get('solo', '') for f in fuentes}
    # Lo que ya estaba y sigue siendo de esta edición se conserva, aunque el canal del medio ya no lo traiga.
    notas = {}
    for n in abrir('news.json', []):
        f = fecha(n.get('at'))
        if f and f >= CORTE and n.get('s') in solo and solo[n['s']] in n['u']:
            notas[n['u']] = n
    estado = {}
    with cf.ThreadPoolExecutor(8) as ex:
        for f, tarea in [(f, ex.submit(leer, f)) for f in fuentes]:
            s = f['nombre']
            try:
                todas, canal = tarea.result()
            except Exception as e:
                estado[s] = {'error': str(e)[:160] or type(e).__name__}
                print('FALLA', s, '-', estado[s]['error'])
                continue
            k = 0
            for n in todas:
                if not CORTE <= n['at'] <= AHORA + D.timedelta(minutes=30) or OMITIR.search(n['u']) or solo[s] not in n['u']:
                    continue
                k += 1
                if n['u'] in notas:
                    continue
                t = n['t'].removeprefix(s + ' - ')
                r = {'s': s, 't': t, 'at': n['at'].strftime('%Y-%m-%dT%H:%M:%SZ'), 'u': n['u']}
                d = corto(n['d'])
                if d and 'youtube.com' not in n['u'] and d[:40].lower() != t[:40].lower():
                    r['d'] = d
                notas[n['u']] = r
            ultima = max((n['at'] for n in todas), default=None)
            estado[s] = {'n': k, 'canal': canal, 'ultima': ultima.strftime('%Y-%m-%dT%H:%M:%SZ') if ultima else None}
            print('ok   ', s, '-', k, 'de esta edición; la más reciente:', estado[s]['ultima'])
    lista = sorted(notas.values(), key=lambda n: n['at'], reverse=True)
    if all('error' in e for e in estado.values()):
        sys.exit('No se pudo leer ninguna fuente; no cambio nada')
    guardar('news.json', lista)
    guardar('estado.json', {'actualizado': AHORA.strftime('%Y-%m-%dT%H:%M:%SZ'), 'fuentes': estado})
    print('Total:', len(lista))

if __name__ == '__main__':
    main()
