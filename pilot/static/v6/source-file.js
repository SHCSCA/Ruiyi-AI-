/* Read the merchant's file entirely inside the PC workbench. No uploads, external
   resources, formula evaluation, persistent storage, or binary floating point for rates. */
(() => {
  'use strict';

  const MiB = 1024 * 1024;
  const LIMIT = {bytes: 24 * MiB, expanded: 128 * MiB, part: 40 * MiB,
    entries: 2048, rows: 50000, columns: 512, cells: 1200000, length: 65536};
  const fail = message => { throw new Error(message); };
  function check(ok, message = '文件结构异常，请重新导出原始文件。') {
    if (!ok) fail(message);
  }
  function decode(bytes, encoding = 'utf-8') {
    return new TextDecoder(encoding, {fatal: true}).decode(bytes);
  }
  function textFile(bytes) {
    try {
      if (bytes[0] === 255 && bytes[1] === 254) return decode(bytes, 'utf-16le');
      if (bytes[0] === 254 && bytes[1] === 255) return decode(bytes, 'utf-16be');
      try { return decode(bytes); } catch {
        if (bytes[0] === 239 && bytes[1] === 187 && bytes[2] === 191) throw Error();
        return decode(bytes, 'gb18030');
      }
    } catch { fail('无法识别文本编码，请用 UTF-8 CSV 重新导出。'); }
  }

  function grid(format, sheet, sheets) {
    const rows = [], rowNumbers = [];
    let width = 0;
    return {
      append(row, n) {
        check(row.length <= LIMIT.columns, '列数超过 512，请缩小导出范围。');
        if (!row.some(cell => cell.trim())) return;
        width = Math.max(width, row.length);
        check(rows.length < LIMIT.rows && (rows.length + 1) * width <= LIMIT.cells,
          '表格超过 5 万行或 120 万个单元格，请分批导出。');
        rows.push(row);
        rowNumbers.push(n);
      },
      finish() {
        check(rows.length > 0, '当前工作表没有数据。');
        for (const row of rows) while (row.length < width) row.push('');
        return {format, sheet, sheets, rows, rowNumbers};
      }
    };
  }

  function delimiter(text, fallback) {
    const counts = new Map([[fallback, 0], [',', 0], ['\t', 0], [';', 0]]);
    let quoted = false;
    for (const ch of text) {
      if (ch === '"') quoted = !quoted;
      if (quoted) continue;
      if (ch === '\r' || ch === '\n') {
        if ([...counts.values()].some(Boolean)) break;
      } else if (counts.has(ch)) counts.set(ch, counts.get(ch) + 1);
    }
    return [...counts.keys()].reduce((a, b) => counts.get(a) >= counts.get(b) ? a : b);
  }

  function delimited(bytes, extension) {
    const text = textFile(bytes);
    check(!text.includes('\0') && !/^\s*<(?:html|table|!doctype|[?]xml)\b/i.test(text),
      '这不是有效的 CSV 或 TSV 文件，请重新导出。');
    const directive = /^sep=([,;\t])(?:\r\n?|\n)/i.exec(text);
    const sep = directive ? directive[1] : delimiter(text, extension === 'tsv' ? '\t' : ',');
    const result = grid(sep === '\t' ? 'tsv' : 'csv', '数据', ['数据']);
    let line = directive ? 2 : 1, start = line, row = [], value = '', quoted = false, ended = false;
    function cell() {
      check(row.length < LIMIT.columns && value.length <= LIMIT.length, '文件列数或单元格长度超限。');
      check(!/^\s*=/.test(value), '第 ' + start + ' 行包含公式标记，请转成普通值后再导入。');
      row.push(value); value = ''; ended = false;
    }
    for (let i = directive?.[0].length || 0; i < text.length; i++) {
      const c = text[i];
      if (quoted) {
        if (c === '"') {
          if (text[i + 1] === '"') { value += '"'; i++; }
          else { quoted = false; ended = true; }
        } else {
          value += c;
          if (c === '\r' || (c === '\n' && text[i - 1] !== '\r')) line++;
        }
      } else if (c === sep) {
        cell();
      } else if (c === '\n' || c === '\r') {
        if (c === '\r' && text[i + 1] === '\n') i++;
        cell(); result.append(row, start);
        row = []; start = ++line;
      } else if (c === '"' && !value && !ended) {
        quoted = true;
      } else {
        check(!ended && c !== '"', '第 ' + start + ' 行引号不匹配，请检查原始文件。');
        value += c;
      }
      check(value.length <= LIMIT.length, '第 ' + start + ' 行单元格过长。');
    }
    check(!quoted, '第 ' + start + ' 行引号未闭合。');
    cell(); result.append(row, start);
    return result.finish();
  }

  const crcTable = Uint32Array.from({length:256}, (_, n) => {
    for (let bit = 0; bit < 8; bit++) n = n & 1 ? 0xedb88320 ^ (n >>> 1) : n >>> 1;
    return n;
  });
  function crc32(bytes) {
    let n = 0xffffffff;
    for (const byte of bytes) n = crcTable[(n ^ byte) & 255] ^ (n >>> 8);
    return (n ^ 0xffffffff) >>> 0;
  }
  async function inflate(payload, length) {
    check(typeof DecompressionStream === 'function', '当前浏览器不支持本地解压，请改用 CSV。');
    let reader;
    try {
      reader = new Blob([payload]).stream().pipeThrough(new DecompressionStream('deflate-raw')).getReader();
    } catch { fail('当前浏览器无法解压 XLSX，请改用 CSV。'); }
    const out = new Uint8Array(length);
    let size = 0;
    try {
      for (;;) {
        const part = await reader.read();
        if (part.done) break;
        if (size + part.value.length > length) { await reader.cancel(); fail('解压长度异常。'); }
        out.set(part.value, size);
        size += part.value.length;
      }
      check(size === length);
      return out;
    } catch { fail('XLSX 压缩内容损坏，请重新导出。'); }
  }

  // Read only in-memory entries named by the workbook. Check both ZIP headers and CRC.
  function archive(bytes) {
    const data = new DataView(bytes.buffer, bytes.byteOffset, bytes.byteLength);
    const u16 = p => data.getUint16(p, true), u32 = p => data.getUint32(p, true);
    let e = bytes.length - 22;
    const minimum = Math.max(0, e - 65535);
    while (e >= minimum && (u32(e) !== 0x06054b50 || e + 22 + u16(e + 20) !== bytes.length)) e--;
    check(e >= minimum, 'XLSX 文件不完整或已加密，请使用未加密的原始导出。');
    const count = u16(e + 10), central = u32(e + 16);
    check(u16(e + 4) === 0 && u16(e + 6) === 0 && u16(e + 8) === count &&
      count > 0 && count <= LIMIT.entries && central + u32(e + 12) === e,
      '不支持分卷、超大或损坏的工作簿。');
    const entries = new Map();
    let at = central, total = 0;
    for (let n = 0; n < count; n++) {
      check(at + 46 <= e && u32(at) === 0x02014b50);
      const flags = u16(at + 8), method = u16(at + 10), crc = u32(at + 16);
      const compressed = u32(at + 20), length = u32(at + 24), nameLength = u16(at + 28);
      const p = u32(at + 42);
      total += length;
      check(length <= LIMIT.part && total <= LIMIT.expanded, '工作簿解压后过大，请缩小导出范围。');
      check(!(flags & 0x41) && [0,8].includes(method) && !u16(at + 34), '请使用未加密的标准 XLSX 文件。');
      check(p + 30 <= central && u32(p) === 0x04034b50 && u16(p + 6) === flags &&
        u16(p + 8) === method && u16(p + 26) === nameLength && nameLength > 0);
      const offset = p + 30 + nameLength + u16(p + 28);
      check(offset + compressed <= central && at + 46 + nameLength <= e);
      if (!(flags & 8)) check(u32(p + 14) === crc && u32(p + 18) === compressed && u32(p + 22) === length);
      const name = decode(bytes.subarray(at + 46, at + 46 + nameLength));
      check(name === decode(bytes.subarray(p + 30, p + 30 + nameLength)) &&
        !entries.has(name) && !/(^\/|\\|\0|(?:^|\/)\.\.?(?:\/|$))/.test(name));
      check(!/(?:^|\/)(?:vbaProject\.bin|externalLinks\/|connections\.xml|queryTables\/)/i.test(name),
        '工作簿包含宏或外部数据连接，请导出纯数值文件。');
      entries.set(name, {offset, length, compressed, method, crc});
      at += 46 + nameLength + u16(at + 30) + u16(at + 32);
    }
    check(at === e);
    return {
      has: name => entries.has(name),
      async xml(name) {
        const entry = entries.get(name);
        check(entry, '缺少工作簿所需的表格或样式。');
        const {offset,length,compressed,method,crc} = entry;
        const payload = bytes.subarray(offset,offset+compressed);
        const raw = method === 0 ? payload : await inflate(payload, length);
        check(raw.length === length && crc32(raw) === crc, '工作簿内容校验失败，请重新导出。');
        const xml = decode(raw);
        check(!/<!DOCTYPE|<!ENTITY|<\?xml-stylesheet/i.test(xml), '不支持工作簿中的外部声明。');
        const doc = new DOMParser().parseFromString(xml, 'application/xml');
        check(doc.documentElement && !doc.getElementsByTagNameNS('*','parsererror').length,
          '工作簿 XML 内容无效。');
        return doc.documentElement;
      }
    };
  }

  const children = (node, name) => Array.from(node?.children || []).filter(e => e.localName === name);
  const first = (node, name) => children(node, name)[0];
  const attr = (node, name) => node?.getAttribute(name) ?? '';
  const enabled = s => s === '1' || s === 'true';
  function index(s, max) {
    check(/^\d{1,9}$/.test(s) && Number(s) <= max, '工作表中的位置或样式编号无效。');
    return Number(s);
  }
  function richText(node) {
    check(node);
    let text = '';
    for (const e of node.children) {
      if (e.localName === 't') text += e.textContent;
      if (e.localName === 'r') text += first(e,'t')?.textContent ?? '';
      check(text.length <= LIMIT.length, '工作表中存在过长的文本。');
    }
    // Excel escapes control characters; decode once to retain literal escaped underscores.
    return text.replace(/_x([0-9a-f]{4})_/gi, (_,hex) => String.fromCharCode(parseInt(hex,16)));
  }
  function formats(root) {
    if (!root) return ['raw'];
    const codes = new Map();
    for (const fmt of children(first(root,'numFmts'),'numFmt')) {
      const id = index(attr(fmt,'numFmtId'),65535);
      check(!codes.has(id));
      codes.set(id, attr(fmt,'formatCode'));
    }
    const styles = children(first(root,'cellXfs'),'xf').map(xf => {
      const id = index(attr(xf,'numFmtId') || '0',65535);
      const custom = codes.get(id)?.replace(/"[^"]*"|\\.|\[[^\]]*\]|_.|\*./g,'') || '';
      if (custom) {
        const parts = custom.split(';').slice(0,3).filter(s=>/[0#?]/.test(s));
        if (parts.some(s=>s.includes('%'))) return parts.every(s=>s.split('%').length===2) ? 'percent':'ambiguous';
        if (/[dy]/i.test(custom)) return 'date';
        return 'raw';
      }
      if ([9,10].includes(id)) return 'percent';
      if ((id>=14 && id<=17) || id===22 || (id>=27 && id<=36) || (id>=50 && id<=58)) return 'date';
      return 'raw';
    });
    return styles.length ? styles : ['raw'];
  }
  function numberCell(s, style, epoch1904) {
    const m = /^([+-]?)(\d*)(?:\.(\d*))?(?:[Ee]([+-]?\d{1,3}))?$/.exec(s);
    check(m && (m[2] || m[3]) && s.length<=512, '工作表中存在无效数值。');
    if (style === 'raw') return s;
    check(style !== 'ambiguous', '同一单元格混用比例和普通数值格式，请检查导出。');
    // Shift decimal digits, never round the source through a JS Number.
    const digits = m[2] + (m[3] || '');
    const point = m[2].length + Number(m[4] || 0) + (style === 'percent' ? 2 : 0);
    const whole = (point<1?'0':digits.slice(0,point).padEnd(point,'0')).replace(/^0+(?=\d)/,'');
    if (style==='percent') {
      const tail = ('0'.repeat(Math.max(0,-point)) + digits.slice(Math.max(0,point))).replace(/0+$/,'');
      return (m[1]==='-' && (whole!=='0'||tail)?'-':'') + whole + (tail ? '.'+tail : '') + '%';
    }
    const serial = index(whole,2958465);
    check(m[1]!=='-' && (epoch1904 ? serial<=2957003 : serial>0 && serial!==60),
      'Excel 日期无效，请检查日期格式或导出文本日期。');
    const epoch = epoch1904 ? Date.UTC(1904,0,1) : Date.UTC(1899,11,31);
    return new Date(epoch + (serial - (!epoch1904 && serial>60 ? 1:0))*86400000).toISOString().slice(0,10);
  }
  function cellValue(cell, shared, styles, epoch1904, ref) {
    const type = attr(cell,'t') || 'n';
    const style = styles[index(attr(cell,'s') || '0',styles.length-1)];
    check(!first(cell,'f'), '单元格 '+ref+' 含公式，请粘贴为值后重新导出。');
    check(type!=='e', '单元格 '+ref+' 存在 Excel 错误，请核实原值。');
    if (type==='inlineStr') return first(cell,'is') ? richText(first(cell,'is')) : '';
    const node = first(cell,'v');
    if (!node) return '';
    const s = node.textContent;
    check(s.length<=LIMIT.length);
    if (type === 's') return shared[index(s,shared.length-1)];
    if (type === 'str') return s;
    if (type === 'b') { check(s==='0'||s==='1'); return s==='1'?'TRUE':'FALSE'; }
    if (type === 'd') {
      check(/^\d{4}-\d{2}-\d{2}(?:$|T)/.test(s));
      return s.slice(0,10);
    }
    check(type === 'n');
    return s.trim() ? numberCell(s.trim(),style,epoch1904) : '';
  }

  async function workbook(bytes, options) {
    const zip = archive(bytes);
    const book = await zip.xml('xl/workbook.xml');
    check(book.localName==='workbook' && !first(book,'externalReferences'));
    const epoch1904 = enabled(attr(first(book,'workbookPr'),'date1904'));
    const parts = new Map();
    for (const part of children(await zip.xml('xl/_rels/workbook.xml.rels'),'Relationship')) {
      const id=attr(part,'Id'), type=attr(part,'Type').split('/').pop();
      check(id && !parts.has(id) && attr(part,'TargetMode').toLowerCase()!=='external',
        '工作簿引用外部数据或关系异常，请重新导出纯数据。');
      const target = attr(part,'Target');
      const name = target.startsWith('/') ? target.slice(1) : 'xl/'+target;
      check(name.startsWith('xl/') && !/(?:^|\/)\.\.?(?:\/|$)|[:\\?#]/.test(name));
      parts.set(id,{type,name});
    }
    const listed = new Map();
    for (const tab of children(first(book,'sheets'),'sheet')) {
      if ((attr(tab,'state')||'visible')!=='visible') continue;
      const id = attr(tab,'r:id') || Array.from(tab.attributes).find(a=>a.localName==='id')?.value;
      const part = parts.get(id), name=attr(tab,'name');
      check(part && name && !listed.has(name));
      if (part.type==='worksheet') listed.set(name,part.name);
    }
    const sheets=[...listed.keys()], sheet=options.sheet ?? sheets[0];
    check(listed.has(sheet), '找不到指定的可见工作表。');
    const lookup = async type => {
      const refs=[...parts.values()].filter(r=>r.type===type);
      check(refs.length<=1);
      const name = refs[0]?.name || 'xl/'+type+'.xml';
      return refs.length || zip.has(name) ? zip.xml(name) : null;
    };
    const styles=formats(await lookup('styles'));
    const shared=children(await lookup('sharedStrings'),'si').map(richText);
    const content=await zip.xml(listed.get(sheet));
    const data=first(content,'sheetData');
    check(content.localName==='worksheet' && data, '工作表结构无效。');
    const result=grid('xlsx',sheet,sheets);
    let previous=0, used=0;
    for (const record of children(data,'row')) {
      const n = attr(record,'r') ? index(attr(record,'r'),1048576) : previous+1;
      check(n>previous && n<=1048576, '工作表行号重复或顺序异常。');
      previous=n;
      const row=[];
      let last=0;
      for (const cell of children(record,'c')) {
        check(++used<=LIMIT.cells, '工作簿单元格过多，请缩小导出范围。');
        const ref=attr(cell,'r');
        let col=last+1;
        if (ref) {
          const m=/^([A-Z]{1,3})([1-9]\d{0,6})$/.exec(ref);
          check(m && Number(m[2])===n, '工作表行列位置异常。');
          col=0;
          for (const ch of m[1]) col=col*26+ch.charCodeAt(0)-64;
        }
        check(col>last && col<=16384, '工作表列号重复或顺序异常。');
        last=col;
        const v=cellValue(cell,shared,styles,epoch1904,ref || String(n));
        if (!v && col>LIMIT.columns) continue;
        check(col<=LIMIT.columns, '列数超过 512，请缩小导出范围。');
        while (row.length<col-1) row.push('');
        row.push(v);
      }
      check(!enabled(attr(record,'hidden')) || !row.some(x=>x.trim()), '工作表有隐藏行，请确认范围并取消隐藏后再导入。');
      result.append(row,n);
    }
    return result.finish();
  }

  async function read(file, options={}) {
    check(file && typeof file.arrayBuffer==='function' && Number.isSafeInteger(file.size) && file.size>0,
      '请选择非空的 Excel 或 CSV 文件。');
    check(file.size<=LIMIT.bytes, '单个文件不能超过 24 MB，请缩小导出范围。');
    const ext = String(file.name || '').split('.').pop().toLowerCase();
    check(['csv','tsv','xlsx'].includes(ext),'支持 XLSX、CSV、TSV，请先转换旧版 XLS 文件。');
    let bytes;
    try { bytes=new Uint8Array(await file.arrayBuffer()); }
    catch { fail('读取文件失败，请检查文件是否仍可访问。'); }
    check(bytes.length===file.size);
    if (ext!=='xlsx') {
      check(!options.sheet || options.sheet==='数据','找不到指定的工作表。');
      return delimited(bytes,ext);
    }
    return workbook(bytes,options);
  }
  window.PilotSourceFile=Object.freeze({read});
})();
