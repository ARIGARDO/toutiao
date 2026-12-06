import test from 'node:test';
import assert from 'node:assert/strict';
import { consumeEvents } from '../src/services/ai.js';

function body(bytes, sizes) {
  let at = 0, i = 0;
  return new ReadableStream({ pull(controller) {
    if (at >= bytes.length) return controller.close();
    const size = sizes[i++ % sizes.length];
    controller.enqueue(bytes.slice(at, at + size)); at += size;
  }});
}

test('decodes UTF-8 and CRLF across arbitrary chunks once', async () => {
  const text = 'event: delta\r\ndata: {"text":"中文"}\r\n\r\nevent: done\r\ndata: {"ok":true}\r\n\r\n';
  for (const sizes of [[1], [2,3,1,4], [100]]) {
    const events = [];
    await consumeEvents(body(new TextEncoder().encode(text), sizes), (event, data) => events.push([event, data]));
    assert.deepEqual(events, [['delta', { text: '中文' }], ['done', { ok: true }]]);
  }
});

test('requires a terminal frame and rejects further events', async () => {
  const encode = value => body(new TextEncoder().encode(value), [1,2,3]);
  await assert.rejects(consumeEvents(encode('event: delta\ndata: {}\n\n'), () => {}), /终态/);
  await assert.rejects(consumeEvents(encode('event: done\ndata: {}\n\nevent: delta\ndata: {}\n\n'), () => {}), /终态/);
});
