/**
 * i18n/fix193p4.js -- strings of the AI assistant: what an Update FTA preview
 * says changed in a node, the notice for a reply cut off at the output limit,
 * and the refusal of the Azure example address.
 *
 * Catalog format (parsed by fta_web/tests/test_catalog_parity.py, so keep it
 * flat, single-quoted, one entry per line): `export default { en: {...},
 * ja: {...} };`. main.js registerStrings() merges it into STRINGS. Keys must
 * not collide with main.js or any other catalog; the parity test enforces it.
 */
export default {
  en: {
    'ai.update.fieldsLine': '{name}: {fields}',
    'ai.update.field.name': 'name',
    'ai.update.field.type': 'type',
    'ai.update.field.notes': 'notes',
    'ai.update.field.parent': 'moved',
    'ai.update.field.links': 'links',
    'ai.update.field.probability': 'probability',
    'ai.update.field.gate': 'gate',
    'ai.update.field.quant': 'quantification',
    'ai.chat.truncated': 'The reply was cut off at the output limit, so its last suggestion was left out because it may be incomplete. Ask for fewer changes at a time, or choose a model with a larger output limit.',
    'ai.endpoint.placeholder': 'The endpoint still contains the example text YOUR-RESOURCE or YOUR-DEPLOYMENT. Replace it with the address of your own resource and deployment.',
  },
  ja: {
    'ai.update.fieldsLine': '{name}（変更: {fields}）',
    'ai.update.field.name': '名前',
    'ai.update.field.type': '種類',
    'ai.update.field.notes': '備考',
    'ai.update.field.parent': '移動',
    'ai.update.field.links': 'リンク',
    'ai.update.field.probability': '確率',
    'ai.update.field.gate': 'ゲート',
    'ai.update.field.quant': '定量化',
    'ai.chat.truncated': '返信が出力の上限で途中で切れました。最後の提案は未完成の可能性があるため除外しました。一度に頼む変更を減らすか、出力上限の大きいモデルを選んでください。',
    'ai.endpoint.placeholder': 'エンドポイントに例の文字列 YOUR-RESOURCE または YOUR-DEPLOYMENT が残っています。ご自身のリソースとデプロイのアドレスに置き換えてください。',
  },
};
