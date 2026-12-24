'use strict';
// zip.js — minimal zip-skrivare utan beroenden (bara node:zlib), för IDML-paket.
// Filerna skrivs i den ordning de läggs till. `store: true` ger okomprimerad post, vilket
// IDML kräver för `mimetype` (första posten, okomprimerad, utan extrafält).

const zlib = require('zlib');

const CRC_TABLE = (() => {
  const t = new Uint32Array(256);
  for (let n = 0; n < 256; n++) {
    let c = n;
    for (let k = 0; k < 8; k++) c = c & 1 ? 0xEDB88320 ^ (c >>> 1) : c >>> 1;
    t[n] = c >>> 0;
  }
  return t;
})();

function crc32(buf) {
  let c = 0xFFFFFFFF;
  for (let i = 0; i < buf.length; i++) c = CRC_TABLE[(c ^ buf[i]) & 0xFF] ^ (c >>> 8);
  return (c ^ 0xFFFFFFFF) >>> 0;
}

function dosTime(d) {
  return {
    time: (d.getHours() << 11) | (d.getMinutes() << 5) | Math.floor(d.getSeconds() / 2),
    date: ((d.getFullYear() - 1980) << 9) | ((d.getMonth() + 1) << 5) | d.getDate(),
  };
}

class ZipWriter {
  constructor() { this.entries = []; }

  add(name, data, { store = false } = {}) {
    const raw = Buffer.isBuffer(data) ? data : Buffer.from(data, 'utf8');
    const body = store ? raw : zlib.deflateRawSync(raw, { level: 9 });
    this.entries.push({ name: Buffer.from(name, 'utf8'), raw, body, method: store ? 0 : 8, crc: crc32(raw) });
    return this;
  }

  toBuffer(date = new Date()) {
    const { time, date: day } = dosTime(date);
    const locals = [], centrals = [];
    let offset = 0;
    for (const e of this.entries) {
      const lh = Buffer.alloc(30);
      lh.writeUInt32LE(0x04034b50, 0);
      lh.writeUInt16LE(20, 4);              // version needed
      lh.writeUInt16LE(0x0800, 6);          // flagga: UTF-8-namn
      lh.writeUInt16LE(e.method, 8);
      lh.writeUInt16LE(time, 10);
      lh.writeUInt16LE(day, 12);
      lh.writeUInt32LE(e.crc, 14);
      lh.writeUInt32LE(e.body.length, 18);
      lh.writeUInt32LE(e.raw.length, 22);
      lh.writeUInt16LE(e.name.length, 26);
      lh.writeUInt16LE(0, 28);              // inga extrafält
      locals.push(lh, e.name, e.body);

      const ch = Buffer.alloc(46);
      ch.writeUInt32LE(0x02014b50, 0);
      ch.writeUInt16LE(20, 4);              // version made by
      ch.writeUInt16LE(20, 6);
      ch.writeUInt16LE(0x0800, 8);
      ch.writeUInt16LE(e.method, 10);
      ch.writeUInt16LE(time, 12);
      ch.writeUInt16LE(day, 14);
      ch.writeUInt32LE(e.crc, 16);
      ch.writeUInt32LE(e.body.length, 20);
      ch.writeUInt32LE(e.raw.length, 24);
      ch.writeUInt16LE(e.name.length, 28);
      ch.writeUInt32LE(offset, 42);
      centrals.push(ch, e.name);
      offset += 30 + e.name.length + e.body.length;
    }
    const cd = Buffer.concat(centrals);
    const end = Buffer.alloc(22);
    end.writeUInt32LE(0x06054b50, 0);
    end.writeUInt16LE(this.entries.length, 8);
    end.writeUInt16LE(this.entries.length, 10);
    end.writeUInt32LE(cd.length, 12);
    end.writeUInt32LE(offset, 16);
    return Buffer.concat([...locals, cd, end]);
  }
}

module.exports = { ZipWriter, crc32 };
