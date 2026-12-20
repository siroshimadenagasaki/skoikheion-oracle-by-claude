#!/usr/bin/env python3
"""Stoikheion MIDI: teclado MIDI -> reglas del libro -> Ableton Live (tiempo real).

Lee el libro (libro.html) desde un archivo local o una URL y lo vuelve a leer
solo cuando cambia. Cada vez que tocás notas:

  * 1 o 2 notas: pasan tal cual (el libro no tiene datos de 1 o 2 notas).
  * 3 o más notas: identifica el set del libro (ej. C E G = 3-11B, modo I),
    lo muestra en pantalla y, en modo "acorde", manda a Live la digitación
    del libro para ese set transpuesta a lo que tocaste.

Uso:
  pip3 install mido python-rtmidi
  python3 stoik_midi.py --libro ../libro.html          # archivo local
  python3 stoik_midi.py --libro https://.../libro.html # URL
  python3 stoik_midi.py --listar                       # ver puertos MIDI

En Live: Preferencias > Link, Tempo & MIDI > entrada "Stoikheion" con Track = On.
En la pista: MIDI From = "Stoikheion" (no tu teclado), si no suena doble.
"""
import argparse
import json
import os
import re
import sys
import threading
import time
import urllib.request

NOMBRES = ['C', 'C#', 'D', 'Eb', 'E', 'F', 'F#', 'G', 'Ab', 'A', 'Bb', 'B']


# ---------------------------------------------------------------- libro ----
GRADO = {1: 0, 2: 2, 3: 4, 4: 5, 5: 7, 6: 9, 7: 11}


def base_pcs(ch):
    """Notas del set con la tónica del libro en 0, según la fórmula (ej. "1 3 5 7").

    Los 'pcs' del capítulo son la forma prima (4-20 Maj7 = 0 1 5 8, tónica B);
    la fórmula da la tónica real. Si la fórmula falta o no coincide con los pcs,
    se usan los pcs. Devuelve (pcs, viene_de_formula).
    """
    grados = []
    for g in ch.get('formula', '').split(' - ')[0].split():
        m = re.match(r'^([1-7])([b#]*)$', g)
        if not m:
            grados = None
            break
        grados.append((GRADO[int(m[1])] + m[2].count('#') - m[2].count('b')) % 12)
    if grados and len(set(grados)) == len(ch['pcs']) and any(
            {(p + t) % 12 for p in ch['pcs']} == set(grados) for t in range(12)):
        return sorted(set(grados)), True
    return list(ch['pcs']), False

def parse_book(html):
    """Extrae el objeto BOOK={...} del HTML del libro."""
    i = html.find('const BOOK=')
    if i < 0:
        raise ValueError('no encontré "const BOOK=" en el libro')
    book, _ = json.JSONDecoder().raw_decode(html, i + len('const BOOK='))
    return book


class Libro:
    """Libro + índice set->capítulo. Se recarga solo cuando la fuente cambia."""

    def __init__(self, fuente, cada=2.0):
        self.fuente, self.cada = fuente, cada
        self.firma = None          # mtime (archivo) o ETag/Last-Modified (URL)
        self.book, self.indice = None, {}
        self.lock = threading.Lock()
        self.recargar(forzar=True)

    def _leer(self):
        if re.match(r'https?://', self.fuente):
            req = urllib.request.Request(self.fuente, method='HEAD')
            with urllib.request.urlopen(req, timeout=10) as r:
                firma = r.headers.get('ETag') or r.headers.get('Last-Modified')
            if firma and firma == self.firma:
                return None, firma
            sep = '&' if '?' in self.fuente else '?'
            with urllib.request.urlopen(f'{self.fuente}{sep}t={int(time.time())}', timeout=30) as r:
                return r.read().decode('utf-8'), firma
        firma = os.stat(self.fuente).st_mtime_ns
        if firma == self.firma:
            return None, firma
        with open(self.fuente, encoding='utf-8') as f:
            return f.read(), firma

    def recargar(self, forzar=False):
        firma = None
        try:
            html, firma = self._leer()
            if html is None:
                return False
            book = parse_book(html)
        except Exception as e:
            if forzar:
                raise
            if firma is not None:
                self.firma = firma  # avisar una sola vez por versión rota
            print(f'! no pude recargar el libro ({e}); sigo con la versión anterior')
            return False
        indice = {}
        for ch in book['chapters']:
            ch['_base'], ch['_formula_ok'] = base_pcs(ch)
            for t in range(12):
                indice.setdefault(frozenset((p + t) % 12 for p in ch['_base']), (ch, t))
        with self.lock:
            self.book, self.indice, self.firma = book, indice, firma
        print(f'· libro cargado: {len(book["chapters"])} sets')
        return True

    def vigilar(self):
        def loop():
            while True:
                time.sleep(self.cada)
                self.recargar()
        threading.Thread(target=loop, daemon=True).start()

    def buscar(self, pcs):
        with self.lock:
            return self.indice.get(frozenset(pcs)), self.book['tuning']


# --------------------------------------------------------------- reglas ----
def celdas(tabla):
    filas = {}
    for c in tabla['cells']:
        filas.setdefault(c['r'], {})[c['c']] = c['t'].strip()
    return [[f.get(i, '') for i in range(tabla['nc'])] for _, f in sorted(filas.items())]


def describir(ch, t, bajo_pc):
    """Texto con lo que dice el libro del set tocado."""
    rel = (bajo_pc - t) % 12
    titulo = re.sub(r'^.*\)\s*|\.idml$', '', ch['file'])
    out = [f'{ch["id"]} {titulo}  tónica {NOMBRES[t]}  fórmula {ch["formula"]}']
    tabs = ch['tables']
    if 'modes' in tabs and rel in ch['_base']:
        filas = celdas(tabs['modes'])
        i = ch['_base'].index(rel)
        if i < len(filas):
            f = filas[i]
            out.append(f'  modo {f[0]}: {f[1]}  ({" ".join(x for x in f[2:-1] if x)})  [en C: {f[-1]}]')
    if 'vector' in tabs:
        v = celdas(tabs['vector'])
        if len(v) >= 2:
            out.append('  vector ' + '  '.join(f'{a}:{b}' for a, b in zip(v[0], v[1])))
    if not ch['_formula_ok']:
        out.append('  ⚠ la fórmula del libro falta o no coincide con las notas del set: tónica tomada de los pcs')
    if ch.get('qa'):
        out.append(f'  ⚠ {len(ch["qa"])} discrepancia(s) para revisar en el libro')
    return '\n'.join(out)


def acorde_del_libro(ch, t, tocadas, tuning):
    """Digitación del libro para este set, transpuesta a lo tocado.

    Prefiere una digitación cuyo bajo sea la misma función que el bajo tocado
    (mismo modo). Devuelve lista de notas MIDI o None si el libro no tiene.
    """
    base = set(ch['_base'])
    bajo = min(tocadas)
    rel_bajo = (bajo - t) % 12
    candidatos = []
    for o in ch.get('open', []):
        notas = sorted(tuning[s] + f for s, f in o['notes'])
        pcs = {n % 12 for n in notas}
        to = o.get('t') if ch['_formula_ok'] else None
        if to is None:  # igual que fitBase() del libro
            to = next((k for k in range(12) if pcs <= {(p + k) % 12 for p in base}), None)
        if to is None:
            continue
        candidatos.append(((((notas[0] - to) % 12) != rel_bajo, -len(pcs)), notas, to))
    if not candidatos:
        return None
    candidatos.sort(key=lambda c: c[0])  # mismo modo primero, luego la más completa
    _, notas, to = candidatos[0]
    shift = t - to
    # octava que deja el bajo de la digitación más cerca del bajo tocado
    shift += 12 * round((bajo - (notas[0] + shift)) / 12)
    return [n + shift for n in notas if 0 <= n + shift <= 127]


class Motor:
    """Junta las notas de un mismo gesto (ventana en ms) y aplica las reglas."""

    def __init__(self, libro, enviar, modo='acorde', ventana_ms=30):
        self.libro, self.enviar, self.modo = libro, enviar, modo
        self.ventana = ventana_ms / 1000
        self.apretadas = {}        # nota -> (canal, velocity)
        self.sonando = []          # (canal, nota) que mandamos a Live
        self.pendiente_desde = None

    def entrada(self, msg, ahora):
        if msg.type == 'note_on' and msg.velocity > 0:
            self.apretadas[msg.note] = (msg.channel, msg.velocity)
            self.pendiente_desde = ahora
        elif msg.type in ('note_off', 'note_on'):
            self.apretadas.pop(msg.note, None)
            if not self.apretadas:
                self._soltar()
                self.pendiente_desde = None
        else:
            self.enviar(msg)       # pedal, pitch bend, CC: pasan tal cual

    def tic(self, ahora):
        if self.pendiente_desde is not None and ahora - self.pendiente_desde >= self.ventana:
            self.pendiente_desde = None
            self._evaluar()

    def _evaluar(self):
        import mido
        tocadas = sorted(self.apretadas)
        if not tocadas:
            return
        canal = self.apretadas[tocadas[0]][0]
        vel = max(v for _, v in self.apretadas.values())
        salida = tocadas
        if len(tocadas) >= 3:
            hallado, tuning = self.libro.buscar({n % 12 for n in tocadas})
            if hallado:
                ch, t = hallado
                print(describir(ch, t, tocadas[0] % 12))
                if self.modo == 'acorde':
                    voz = acorde_del_libro(ch, t, tocadas, tuning)
                    if voz:
                        salida = voz
                        print('  → acorde del libro: ' + ' '.join(f'{NOMBRES[n % 12]}{n // 12 - 1}' for n in voz))
                    else:
                        print('  → el libro no trae digitación para este set: pasan tus notas')
            else:
                print('· ' + ' '.join(NOMBRES[n % 12] for n in tocadas) + ': no está en el libro')
        self._soltar()
        for n in salida:
            self.enviar(mido.Message('note_on', channel=canal, note=n, velocity=vel))
            self.sonando.append((canal, n))

    def _soltar(self):
        import mido
        for canal, n in self.sonando:
            self.enviar(mido.Message('note_off', channel=canal, note=n, velocity=0))
        self.sonando = []


# ----------------------------------------------------------------- main ----
def main():
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument('--libro', default=os.path.join(os.path.dirname(os.path.abspath(__file__)), '..', 'libro.html'),
                    help='ruta o URL de libro.html (por defecto ../libro.html)')
    ap.add_argument('--entrada', help='parte del nombre del teclado MIDI (por defecto el primero)')
    ap.add_argument('--salida', default='Stoikheion', help='nombre del puerto virtual para Live')
    ap.add_argument('--modo', choices=['acorde', 'identificar'], default='acorde')
    ap.add_argument('--ventana', type=int, default=30, help='ms para juntar notas de un acorde')
    ap.add_argument('--listar', action='store_true', help='lista puertos MIDI y sale')
    a = ap.parse_args()

    import mido
    if a.listar:
        print('Entradas:', mido.get_input_names())
        print('Salidas: ', mido.get_output_names())
        return

    libro = Libro(a.libro)
    libro.vigilar()

    nombres = [n for n in mido.get_input_names() if a.salida not in n]
    if a.entrada:
        nombres = [n for n in nombres if a.entrada.lower() in n.lower()]
    if not nombres:
        sys.exit('No encontré el teclado MIDI. Probá --listar.')
    entrada = mido.open_input(nombres[0])
    salida = mido.open_output(a.salida, virtual=True)
    print(f'· {nombres[0]} → reglas ({a.modo}) → puerto "{a.salida}". Ctrl+C para salir.')

    motor = Motor(libro, salida.send, a.modo, a.ventana)
    try:
        while True:
            for msg in entrada.iter_pending():
                motor.entrada(msg, time.monotonic())
            motor.tic(time.monotonic())
            time.sleep(0.001)
    except KeyboardInterrupt:
        pass
    finally:
        motor._soltar()
        salida.reset()


if __name__ == '__main__':
    main()
