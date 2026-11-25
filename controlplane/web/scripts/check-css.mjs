#!/usr/bin/env node
/**
 * check-css.mjs — gerbang CSS terukur untuk SPA (N8).
 *
 * Membandingkan kelas yang DIPAKAI di src/**\/*.tsx (statis, dari className
 * string / template literal / cabang ternary) dengan kelas yang DIDEFINISIKAN
 * di src/tokens.css (termasuk selektor gabungan seperti .badge.green).
 *
 * Pelanggaran = exit 1:
 *   1. kelas statis dipakai tapi tidak didefinisikan;
 *   2. .stat-card tanpa display:flex|grid dan padding;
 *   3. .kv-list tanpa grid-template-columns dua kolom.
 *
 * Jalankan: node scripts/check-css.mjs
 */
import fs from 'node:fs'
import path from 'node:path'
import { fileURLToPath } from 'node:url'

const root = path.resolve(path.dirname(fileURLToPath(import.meta.url)), '..')
const srcDir = path.join(root, 'src')
const cssFile = path.join(srcDir, 'tokens.css')

const isClassToken = (t) => /^-?[_a-zA-Z][\w-]*$/.test(t)

/**
 * Kumpulkan token kelas dari sebuah ekspresi className.
 * Mengembalikan `{ classes, families }`:
 *   - classes  : nama kelas utuh (statis + literal cabang ternary/template);
 *   - families : prefiks dinamis (`sev-`, `ws-`, `nav-`) dari potongan template
 *                yang berakhir `-`. Prefiks ini tidak bisa diuji per-nilai, tapi
 *                harus punya MINIMAL satu kelas terdefinisi — kalau tidak,
 *                salah tulis prefiks lolos tanpa jejak.
 */
function tokensFromExpression(expr) {
  // Literal perbandingan (`ws === 'connected'`) bukan nama kelas — buang dulu
  // supaya yang tersisa hanya cabang hasil ternary/template.
  const branches = expr.replace(/(===|!==|==|!=)\s*('[^']*'|"[^"]*")/g, '$1 ')
  const classes = []
  const families = new Set()
  const pushText = (text) => {
    for (const raw of text.split(/\s+/)) {
      const t = raw.trim()
      if (!t || !isClassToken(t)) continue
      // Potongan template seperti `sev-` / `ws-` bukan nama kelas utuh: catat
      // prefiksnya sebagai family supaya tetap terverifikasi minimal.
      if (t.endsWith('-')) { if (!t.startsWith('-')) families.add(t); continue }
      if (t.startsWith('-')) continue
      classes.push(t)
    }
  }
  const pushQuoted = (text) => pushText(text)

  // Template literal: ambil bagian statis + string literal di dalam ${...}.
  const templateRe = /`([\s\S]*?)`/g
  let m
  let foundTemplate = false
  while ((m = templateRe.exec(branches)) !== null) {
    foundTemplate = true
    const parts = m[1].split(/\$\{([\s\S]*?)\}/g)
    parts.forEach((part, i) => {
      if (i % 2 === 0) pushText(part)
      else for (const q of part.matchAll(/'([^']*)'|"([^"]*)"/g)) pushQuoted(q[1] ?? q[2] ?? '')
    })
  }
  if (!foundTemplate) {
    const ternary = branches.split('?')
    // `cond ? 'a' : 'b'` — cond dibuang, semua cabang string diambil.
    const body = ternary.length > 1 ? ternary.slice(1).join('?') : branches
    for (const q of body.matchAll(/'([^']*)'|"([^"]*)"/g)) pushQuoted(q[1] ?? q[2] ?? '')
  }
  return { classes, families }
}

/** Baca nilai className={...} dengan kurung kurawal berimbang. */
function readBalanced(text, start) {
  let depth = 0
  let quote = null
  for (let i = start; i < text.length; i += 1) {
    const ch = text[i]
    if (quote) {
      if (ch === '\\') { i += 1; continue }
      if (ch === quote) quote = null
      continue
    }
    if (ch === "'" || ch === '"' || ch === '`') { quote = ch; continue }
    if (ch === '{') depth += 1
    else if (ch === '}') {
      depth -= 1
      if (depth === 0) return text.slice(start + 1, i)
    }
  }
  return text.slice(start + 1)
}

/**
 * Kelas yang dikembalikan helper seperti `statusClass()`/`sevClass()` tidak
 * terlihat dari atribut `className` — nilainya masuk lewat `${statusClass(x)}`.
 * Literal di dalam helper yang DIPANGGIL semacam itu wajib kelas terdefinisi
 * (atau string kosong), kalau tidak salah tulis lolos gerbang tanpa jejak.
 *
 * Hanya helper yang benar-benar dipanggil dari className yang diperiksa, dan
 * helper yang tubuhnya tidak bisa dibaca dilaporkan (bukan digagalkan diam-diam).
 */
function helperClasses(src) {
  const called = new Set()
  for (const m of src.matchAll(/\$\{\s*(\w+)\s*\(/g)) {
    if (/Class$|Tone$/.test(m[1])) called.add(m[1])
  }
  const literals = []
  const unparsed = []
  for (const name of called) {
    const head = new RegExp(`function\\s+${name}\\s*\\(`).exec(src)
    if (!head) { unparsed.push(name); continue }
    // Lompati parameter, lalu ambil blok fungsi dengan kurung berimbang.
    const paramsStart = head.index + head[0].length - 1
    const paramsEnd = src.indexOf(')', paramsStart)
    const braceAt = src.indexOf('{', paramsEnd < 0 ? paramsStart : paramsEnd)
    if (paramsEnd < 0 || braceAt < 0) { unparsed.push(name); continue }
    const body = readBalanced(src, braceAt)
    // Buang literal pembanding (`s === 'active'`) — itu nilai status, bukan kelas.
    const stripped = body.replace(/(===|!==|==|!=)\s*('[^']*'|"[^"]*")/g, '$1 ')
    for (const q of stripped.matchAll(/'([^']*)'|"([^"]*)"/g)) {
      const lit = q[1] ?? q[2] ?? ''
      for (const t of lit.split(/\s+/)) if (t && isClassToken(t)) literals.push(`${t} (via ${name})`)
    }
  }
  return { literals, unparsed }
}

function extractUsed(src) {
  const used = new Set()
  const families = new Set() // prefiks dinamis (`sev-`, `ws-`) di file ini
  const re = /className\s*=\s*/g
  let m
  while ((m = re.exec(src)) !== null) {
    const at = m.index + m[0].length
    const ch = src[at]
    if (ch === '"' || ch === "'") {
      const end = src.indexOf(ch, at + 1)
      for (const t of src.slice(at + 1, end).split(/\s+/)) if (isClassToken(t)) used.add(t)
    } else if (ch === '{') {
      const parsed = tokensFromExpression(readBalanced(src, at))
      for (const t of parsed.classes) used.add(t)
      for (const f of parsed.families) families.add(f)
    }
  }
  return { used, families }
}

/**
 * Parse CSS menjadi daftar {selector, body, media} + himpunan kelas terdefinisi.
 * Aturan di dalam `@media (...) { ... }` ikut dipindai — kalau tidak, kelas
 * responsif (mis. .overview-grid di @media) akan salah dilaporkan hilang.
 */
function parseCss(css, media = '') {
  const clean = css.replace(/\/\*[\s\S]*?\*\//g, '')
  const rules = []
  let selStart = 0
  for (let i = 0; i < clean.length; i += 1) {
    const ch = clean[i]
    if (ch === '{') {
      const selector = clean.slice(selStart, i).trim()
      let depth = 1
      let j = i + 1
      for (; j < clean.length; j += 1) {
        if (clean[j] === '{') depth += 1
        else if (clean[j] === '}') { depth -= 1; if (depth === 0) break }
      }
      const body = clean.slice(i + 1, j)
      if (selector.startsWith('@')) {
        // @media / @supports / @keyframes — pindai isi aturan bersarang.
        if (selector.startsWith('@media')) rules.push(...parseCss(body, selector).rules)
      } else if (selector) {
        rules.push({ selector, body, media })
      }
      i = j
      selStart = j + 1
    } else if (ch === '}' || ch === ';') {
      selStart = i + 1
    }
  }
  const classes = new Set()
  for (const { selector } of rules) {
    for (const c of selector.matchAll(/\.(-?[_a-zA-Z][\w-]*)/g)) classes.add(c[1])
  }
  return { rules, classes }
}

/** Apakah selektor memakai .cls sebagai kelas tunggal (bukan .cls.other). */
function usesBareClass(selector, cls) {
  const parts = selector.split(',')
  for (const part of parts) {
    if (part.includes('#') || part.includes('%')) continue
    for (const c of part.matchAll(/\.(-?[_a-zA-Z][\w-]*)/g)) {
      if (c[1] !== cls) continue
      const after = part.slice(c.index + c[0].length)
      const before = part.slice(0, c.index)
      const compoundAfter = /^[.\w-]/.test(after)
      const compoundBefore = /[._a-zA-Z0-9-]$/.test(before.replace(/\s+$/, '')) && /[.\w-]$/.test(before)
      if (!compoundAfter && !compoundBefore) return true
    }
  }
  return false
}

function walk(dir) {
  const out = []
  for (const entry of fs.readdirSync(dir, { withFileTypes: true })) {
    const p = path.join(dir, entry.name)
    if (entry.isDirectory()) out.push(...walk(p))
    else if (/\.tsx$/.test(entry.name)) out.push(p)
  }
  return out
}

const css = fs.readFileSync(cssFile, 'utf8')
const { rules, classes: defined } = parseCss(css)

const files = walk(srcDir)
const usage = new Map() // kelas -> Set(file relatif)
const families = new Map() // prefiks dinamis (mis. `sev-`) -> Set(file relatif)
const helperLiterals = [] // kelas literal dari helper yang dipanggil className
const helperUnparsed = [] // helper yang tidak bisa dibaca — dilaporkan, bukan diabaikan
for (const file of files) {
  const rel = path.relative(root, file).replace(/\\/g, '/')
  const src = fs.readFileSync(file, 'utf8')
  const parsed = extractUsed(src)
  for (const cls of parsed.used) {
    if (!usage.has(cls)) usage.set(cls, new Set())
    usage.get(cls).add(rel)
  }
  for (const fam of parsed.families) {
    if (!families.has(fam)) families.set(fam, new Set())
    families.get(fam).add(rel)
  }
  const helpers = helperClasses(src)
  helperLiterals.push(...helpers.literals.map((t) => `${t} (${rel})`))
  helperUnparsed.push(...helpers.unparsed.map((n) => `${n}() (${rel})`))
}

const violations = []

const undefinedClasses = [...usage.keys()].filter((c) => !defined.has(c)).sort()
for (const cls of undefinedClasses) {
  violations.push(`kelas dipakai tapi tidak didefinisikan: .${cls} (${[...usage.get(cls)].join(', ')})`)
}

// Kelas dinamis (`sev-${x}`, `ws-${x}`) tidak bisa diuji per-nilai, tapi
// prefiksnya WAJIB punya minimal satu kelas terdefinisi — mencegah typo
// prefiks lolos tanpa jejak karena parser membuang potongan berakhiran `-`.
const familyNames = [...families.keys()].sort()
for (const fam of familyNames) {
  const hasAny = [...defined].some((c) => c.startsWith(fam))
  if (!hasAny) violations.push(`prefiks kelas dinamis .${fam}* tidak punya satu pun kelas terdefinisi (${[...families.get(fam)].join(', ')})`)
}

// Literal kelas di helper (`statusClass`, `sevClass`, …) masuk lewat
// `${helper(x)}` dan tidak terlihat dari atribut className. Periksa juga.
for (const entry of helperLiterals) {
  const name = entry.split(' ')[0]
  if (!defined.has(name)) violations.push(`kelas dari helper tidak didefinisikan: .${entry}`)
}
for (const entry of helperUnparsed) {
  violations.push(`helper kelas tidak bisa dibaca parser — periksa manual: ${entry}`)
}

// .stat-card wajib punya display:flex|grid dan padding pada aturan DASAR
// (di luar @media) — cacat yang terlihat di render berasal dari aturan dasar.
const statRules = rules.filter((r) => r.media === '' && usesBareClass(r.selector, 'stat-card'))
if (statRules.length === 0) violations.push('.stat-card tidak punya aturan dasar di tokens.css')
else {
  const body = statRules.map((r) => r.body).join(';')
  if (!/display\s*:\s*(flex|grid)/.test(body)) violations.push('.stat-card wajib display:flex|grid')
  if (!/(^|;)\s*padding\s*:/.test(body)) violations.push('.stat-card wajib punya padding')
}

// .kv-list wajib dua kolom.
const kvRules = rules.filter((r) => r.media === '' && usesBareClass(r.selector, 'kv-list'))
const kvCols = kvRules
  .map((r) => (r.body.match(/grid-template-columns\s*:\s*([^;}]+)/) || [])[1])
  .filter(Boolean)
if (kvCols.length === 0) violations.push('.kv-list wajib grid-template-columns dua kolom')
else if (!kvCols.some((v) => v.trim().split(/\s+/).length >= 2)) {
  violations.push(`.kv-list grid-template-columns harus dua kolom (ditemukan: ${kvCols.join(' | ')})`)
}

console.log(`check-css: ${files.length} file TSX · ${usage.size} kelas dipakai · ${defined.size} kelas didefinisikan · ${familyNames.length} prefiks dinamis · ${helperLiterals.length} kelas helper terverifikasi`)
if (violations.length) {
  console.error(`\n${violations.length} pelanggaran:`)
  for (const v of violations) console.error(`  - ${v}`)
  process.exit(1)
}
console.log('check-css: OK — tidak ada kelas hilang, .stat-card & .kv-list memenuhi aturan.')
