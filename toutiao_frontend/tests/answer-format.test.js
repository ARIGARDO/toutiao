import test from 'node:test';
import assert from 'node:assert/strict';
import { marked } from 'marked';
import { formatAnswerMarkdown } from '../src/services/answer-format.js';

test('separates a collapsed numbered summary and its final note', () => {
  const text = '**新闻汇总**： 1. **第一条**：增长35% [E1]。 2. **第二条**：金额1.3亿元 [E2]。 &gt; 注：资料有限。';
  const html = marked.parse(formatAnswerMarkdown(text));
  assert.match(html, /<ol>/);
  assert.equal((html.match(/<li>/g) || []).length, 2);
  assert.match(html, /<blockquote>/);
  assert.match(html, /1\.3亿元/);
  assert.match(html, /\[E1\]/);
});

test('keeps fenced and inline code and regular prose unchanged', () => {
  const code = '```text\n1. **a** 2. **b**\n```\n`1. **a** 2. **b**`\n版本 1.3 和 2.4。';
  assert.equal(formatAnswerMarkdown(code), code);
});

test('separates ordinary numbered news entries without altering decimals', () => {
  const text = '科技新闻： 1. OpenAI发布GPT-4.5，准确率提升92% [E1]。 2. 中国科技创新投入3.1万亿元 [E2]。 3. 欧盟通过法规 [E3]。';
  const html = marked.parse(formatAnswerMarkdown(text));
  assert.equal((html.match(/<li>/g) || []).length, 3);
  assert.match(html,/GPT-4\.5/);
  assert.match(html,/3\.1万亿元/);
});

test('leaves isolated versions and nonsequential numeric references alone', () => {
  const text='版本 1. release 和版本 3. preview 并非新闻列表。';
  assert.equal(formatAnswerMarkdown(text),text);
});


test('repairs compact markdown headings and separates bold section titles', () => {
  const html=marked.parse(formatAnswerMarkdown('##科技新闻\n第一段。 **新闻要点**：以下是内容。'));
  assert.match(html, /<h2>科技新闻<\/h2>/);
  assert.match(html, /<p><strong>新闻要点<\/strong>/);
});
