/**
 * i18n/diagram.js -- 1.7 diagram-panel strings (workstream B): style and
 * layout settings, the FV overlay legend. The 1.6 `diagram.*` keys stay in
 * main.js; these use `diagram17.*` so the two can never collide.
 */
export default {
  en: {
    'diagram17.style': 'Style',
    'diagram17.styleCompact': 'Compact boxes',
    'diagram17.styleSymbols': 'Standard symbols',
    'diagram17.layout': 'Layout',
    'diagram17.layoutLR': 'Left → right',
    'diagram17.layoutTB': 'Top → down',
    'diagram17.settings': 'Diagram settings',
    'diagram17.legendFv': 'Fussell-Vesely importance',
    'diagram17.legendLow': 'low',
    'diagram17.legendHigh': 'high',
    'diagram17.fontAuto': 'Auto-detect',
    'diagram17.fontSystem': 'System default',
    'diagram17.pngNative': 'PNG export: system Graphviz',
    'diagram17.rootMcub': 'Top box: top-event probability by MCUB (repeated events counted once), with its tree-walk value. Other boxes: tree-walk values.',
    'diagram17.rootCapped': 'Top box: quick estimate by MCUB from the cut sets the summary kept (capped), with its tree-walk value. Other boxes: tree-walk values.',
    'diagram17.rootIncomplete': 'Top box: no number, the cut sets could not be completed and the tree-walk value is not confirmed for this tree (it is wrong with repeated events or XOR). Other boxes: tree-walk values.',
  },
  ja: {
    'diagram17.style': '表示形式',
    'diagram17.styleCompact': 'コンパクト（箱）',
    'diagram17.styleSymbols': '標準記号',
    'diagram17.layout': 'レイアウト',
    'diagram17.layoutLR': '左 → 右',
    'diagram17.layoutTB': '上 → 下',
    'diagram17.settings': '図の設定',
    'diagram17.legendFv': 'Fussell-Vesely 重要度',
    'diagram17.legendLow': '低',
    'diagram17.legendHigh': '高',
    'diagram17.fontAuto': '自動検出',
    'diagram17.fontSystem': 'システムの既定',
    'diagram17.pngNative': 'PNG 出力: システムの Graphviz',
    'diagram17.rootMcub': '最上段の箱: MCUB（重複事象を1回だけ数える）による頂上事象の確率と、そのツリー計算値。その他の箱: ツリー計算値。',
    'diagram17.rootCapped': '最上段の箱: サマリーが残したカットセットから求めた MCUB の簡易見積もり（打ち切りあり）と、そのツリー計算値。その他の箱: ツリー計算値。',
    'diagram17.rootIncomplete': '最上段の箱: 数値なし。カットセットを完了できず、この木のツリー計算値は未確認です（重複事象または XOR があると正しくありません）。その他の箱: ツリー計算値。',
  },
};
