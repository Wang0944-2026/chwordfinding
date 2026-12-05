// =========================================================
// 國語找字遊戲 後端資料庫系統 Version 11.6 (v11.6)
// 1. 強制鎖定排行榜 A~F 欄座標：A單元、B姓名、C花費時間、D分數、E時間戳記、F設備資訊
// 2. 採取「同單元、同學生唯一最佳紀錄制 (Upsert)」，保留最高分（同分取最快時間）且不重複堆疊資料列
// 3. 「學生名單」D欄為特殊生（依欄位內的 % 數動態調整目標分數標準，無標籤化處理）、E欄為管理員（具備開發者與課別管理權限）；支援 1～4 碼班級（如 8 / 8 / 88 → 80888 與 8888）
// 4. 由系統頁籤「設定」控制各單元顯示／隱藏狀態（B欄）與排序（E欄），並支援前端管理員模式即時切換與排序
// 5. 持久化各單元統計至 PropertiesService + 延長 init/leaderboard 快取 TTL + 單頁編輯精準清快取，大幅縮短大廳載入耗時
// =========================================================

// 系統保留的工作表名稱（不會被當成測驗單元顯示在大廳）
var SYSTEM_SHEETS = ['排行榜', '學生名單', '管理員名單', '設定', '說明', '成績紀錄'];

// 快取鍵值設定（升級版次時同步更新，避免殘留舊快取）
var CACHE_KEY_INIT_META = 'CHWORD_INIT_META_V116';
var CACHE_KEY_LB = 'CHWORD_LB_V116';
var CACHE_KEY_UNIT_PREFIX = 'CHWORD_UNIT_V116_';
var PROP_KEY_UNIT_STATS = 'CHWORD_UNIT_STATS_V116';

// =========================================
// 輔助函式：CacheService 快取讀寫封裝
// =========================================
function getCachedJson(key) {
  try {
    var cache = CacheService.getScriptCache();
    var raw = cache.get(key);
    if (raw) return JSON.parse(raw);
  } catch (e) {}
  return null;
}

function putCachedJson(key, obj, ttlSeconds) {
  try {
    var str = JSON.stringify(obj);
    // Google CacheService 單一鍵值上限為 100KB (以 UTF-8 位元組計算)
    var byteLen = Utilities.newBlob(str).getBytes().length;
    if (byteLen < 95000) {
      var cache = CacheService.getScriptCache();
      cache.put(key, str, ttlSeconds || 60);
    }
  } catch (e) {}
}

function removeCacheKeys(keys) {
  try {
    var cache = CacheService.getScriptCache();
    cache.removeAll(keys);
  } catch (e) {}
}

// =========================================
// 輔助函式：單元統計摘要持久化 (PropertiesService)
// 避免 init 快取過期或重整時重掃全部 18 個分頁造成逾時
// =========================================
function getUnitStatsProps() {
  try {
    var raw = PropertiesService.getScriptProperties().getProperty(PROP_KEY_UNIT_STATS);
    if (raw) {
      var parsed = JSON.parse(raw);
      if (parsed && typeof parsed === 'object') return parsed;
    }
  } catch (e) {}
  return {};
}

function saveUnitStatsProps(statsMap) {
  try {
    var str = JSON.stringify(statsMap || {});
    if (Utilities.newBlob(str).getBytes().length < 8500) {
      PropertiesService.getScriptProperties().setProperty(PROP_KEY_UNIT_STATS, str);
    }
  } catch (e) {}
}

function invalidateUnitStatsProp(sheetName) {
  if (!sheetName) return;
  try {
    var stats = getUnitStatsProps();
    if (Object.prototype.hasOwnProperty.call(stats, sheetName)) {
      delete stats[sheetName];
      saveUnitStatsProps(stats);
    }
  } catch (e) {}
}

function computeSingleUnitStats(sheet, sheetName) {
  var sData = sheet.getDataRange().getValues();
  if (!sData || sData.length <= 1) return null;

  var sHeaders = sData[0];
  var wordColIdx = 0;
  for (var hc = 0; hc < Math.min(sHeaders.length, 10); hc++) {
    var hName = String(sHeaders[hc]).replace(/\s+/g, '');
    if (hName.indexOf('語詞') !== -1 || hName.indexOf('單字') !== -1 || hName.indexOf('成語') !== -1) {
      wordColIdx = hc;
      break;
    }
  }

  var wordCount = 0;
  var totalChars = 0;
  var lessonWords = [];
  for (var sr = 1; sr < sData.length; sr++) {
    var wStr = String(sData[sr][wordColIdx] || '').trim();
    if (wStr !== '') {
      wordCount++;
      totalChars += wStr.length;
      if (lessonWords.indexOf(wStr) === -1) {
        lessonWords.push(wStr);
      }
    }
  }

  if (wordCount <= 0) return null;

  var maxBlanks = getMaxBlanksForUnit(sheetName);
  var phase2MaxScore = countUnitStoryPhase2MaxScore(sData, lessonWords, maxBlanks);
  var maxScore = (totalChars * 50) + (wordCount * 50) + phase2MaxScore;
  return {
    wordCount: wordCount,
    totalChars: totalChars,
    maxScore: maxScore
  };
}

// =========================================
// 試算表編輯自動清快取觸發器 (onEdit)
// 只要老師修改試算表內任何故事、語詞或名單儲存格，當下立即清除對應快取
// =========================================
function onEdit(e) {
  try {
    var keysToRemove = [CACHE_KEY_INIT_META];
    if (e && e.range) {
      var sheet = e.range.getSheet();
      if (sheet) {
        var sheetName = sheet.getName();
        if (sheetName === '排行榜') {
          keysToRemove.push(CACHE_KEY_LB);
        } else if (SYSTEM_SHEETS.indexOf(sheetName) === -1) {
          keysToRemove.push(CACHE_KEY_UNIT_PREFIX + sheetName);
          invalidateUnitStatsProp(sheetName);
        }
      }
    }
    removeCacheKeys(keysToRemove);
  } catch (err) {}
}

// =========================================
// 輔助函式：判斷單元每篇短文的挖空數量上限
// 僅單一課次「第一課～第七課(或第1～7課)」維持 7 格；其餘第八課(含)以後與所有新建頁籤一律 10 格
// =========================================
function getMaxBlanksForUnit(unitName) {
  if (!unitName) return 10;
  var s = String(unitName).trim();
  if (/^第([一二三四五六七1-7])課(?:\s|$)/.test(s)) {
    return 7;
  }
  return 10;
}

// =========================================
// 輔助函式：將儲存格 RichTextValue 轉為保留底線 (<u>專名號</u>) 的字串
// =========================================
function extractStoryWithFormatting(richTextValue, fallbackValue) {
  try {
    if (!richTextValue) {
      return String(fallbackValue || '').replace(/^[\r\n]+|[\s]+$/g, '');
    }
    var runs = richTextValue.getRuns();
    if (!runs || runs.length === 0) {
      return String(fallbackValue || richTextValue.getText() || '').replace(/^[\r\n]+|[\s]+$/g, '');
    }
    var result = '';
    for (var i = 0; i < runs.length; i++) {
      var runText = runs[i].getText();
      var style = runs[i].getTextStyle();
      if (style && style.isUnderline()) {
        result += runText.replace(/([^\r\n　\s，。、！？；：「」『』（）《》〈〉]+)/g, '<u>$1</u>');
      } else {
        result += runText;
      }
    }
    result = result.replace(/<\/u><u>/g, '');
    return result.replace(/^[\r\n]+|[\s]+$/g, '');
  } catch (err) {
    return String(fallbackValue || '').replace(/^[\r\n]+|[\s]+$/g, '');
  }
}

// =========================================
// 輔助函式：容錯解析花費時間（支援純秒數、mm:ss 字串或試算表時間格式）
// =========================================
function parseTimeSeconds(val) {
  if (val === null || val === undefined || val === '') return 9999;
  if (typeof val === 'number' && !isNaN(val)) {
    return Math.max(0, Math.round(val));
  }
  if (val instanceof Date) {
    // 若試算表將 "02:35" 自動轉為時間物件，依時分秒推算合理秒數
    var h = val.getHours();
    var m = val.getMinutes();
    var sec = val.getSeconds();
    if (h > 0 && sec === 0) {
      return h * 60 + m;
    }
    return h * 3600 + m * 60 + sec;
  }
  var str = String(val).trim();
  if (!str) return 9999;
  var mmss = str.match(/^(\d{1,3}):(\d{1,2})(?::(\d{1,2}))?$/);
  if (mmss) {
    if (mmss[3] !== undefined) {
      return parseInt(mmss[1], 10) * 3600 + parseInt(mmss[2], 10) * 60 + parseInt(mmss[3], 10);
    }
    return parseInt(mmss[1], 10) * 60 + parseInt(mmss[2], 10);
  }
  var cleaned = str.replace(/[^\d.]/g, '');
  if (!cleaned) return 9999;
  var parsed = Number(cleaned);
  return isNaN(parsed) ? 9999 : Math.max(0, Math.round(parsed));
}

// =========================================
// 輔助函式：判斷欄位是否有打勾（Ｖ / V / v / ✓ / ✔ / true）
// =========================================
function isIdentityChecked(val) {
  if (val === true) return true;
  if (val === null || val === undefined) return false;
  var str = String(val).replace(/\s+/g, '');
  if (!str) return false;
  var upper = str.toUpperCase();
  if (upper === 'V' || upper === 'Ｖ' || upper === 'TRUE' || upper === 'YES' || upper === 'Y' || str === '✓' || str === '✔' || str === '☑' || str === '勾' || str === '是') {
    return true;
  }
  if (str.indexOf('✓') !== -1 || str.indexOf('✔') !== -1 || str.indexOf('☑') !== -1) {
    return true;
  }
  if (/(?:^|[^A-Za-z])[VvＶ](?:$|[^A-Za-z])/.test(str)) {
    return true;
  }
  return false;
}

// =========================================
// 輔助函式：解析「學生名單」D欄（特殊生）內的百分比數值
// 支援格式：80%、0.8、80、75% 等，若僅打勾 (V) 則預設為 0.80 (80%)
// =========================================
function parseSpecialPassRatio(val) {
  if (val === null || val === undefined || val === '') return null;
  if (typeof val === 'number' && !isNaN(val)) {
    if (val > 0 && val <= 1) return Number(val.toFixed(4));
    if (val > 1 && val <= 100) return Number((val / 100).toFixed(4));
    return null;
  }
  var str = String(val).replace(/\s+/g, '');
  if (!str) return null;

  // 將全形數字與全形百分比符號轉為半形
  str = str.replace(/[\uff10-\uff19]/g, function(ch) {
    return String.fromCharCode(ch.charCodeAt(0) - 0xfee0);
  }).replace(/％/g, '%');

  var numMatch = str.match(/^(\d+(?:\.\d+)?)%?$/);
  if (numMatch) {
    var num = parseFloat(numMatch[1]);
    if (!isNaN(num)) {
      if (num > 0 && num <= 1 && str.indexOf('%') === -1) {
        return Number(num.toFixed(4));
      }
      if (num > 0 && num <= 100) {
        return Number((num / 100).toFixed(4));
      }
    }
  }

  if (isIdentityChecked(val)) {
    return 0.80;
  }
  return null;
}

// =========================================
// 輔助函式：嚴格解析「學生名單」資料列與 D欄(特殊生%數)、E欄(管理員) 狀態
// =========================================
function parseAccountRow(row) {
  if (!row || row.length === 0) return { account: '', aliases: [], specialRatio: null, isAdmin: false };
  var col0 = String(row[0] !== undefined && row[0] !== null ? row[0] : '').replace(/\s+/g, '');
  var col1 = row.length > 1 ? String(row[1] !== undefined && row[1] !== null ? row[1] : '').replace(/\s+/g, '') : '';
  var col2 = row.length > 2 ? String(row[2] !== undefined && row[2] !== null ? row[2] : '').replace(/\s+/g, '') : '';

  if (!col0) return { account: '', aliases: [], specialRatio: null, isAdmin: false };

  var fullAccount = '';
  var aliases = [];

  // 情況 1：分三欄存放 [A:班級, B:座號, C:姓名, D:特殊生, E:管理員] (例如 605 | 01 | 王小明，或 8 | 8 | 88)
  if (/^\d{1,4}$/.test(col0) && /^\d{1,2}$/.test(col1) && col2 !== '' && !isIdentityChecked(row[2])) {
    var seatPadded = (col1.length === 1) ? ('0' + col1) : col1;
    fullAccount = col0 + seatPadded + col2;
    if (col0.length <= 2) {
      var seatNumStr = String(parseInt(col1, 10));
      var compactAlias = col0 + seatNumStr + col2;
      if (compactAlias !== fullAccount && aliases.indexOf(compactAlias) === -1) {
        aliases.push(compactAlias);
      }
      if (col1.length === 1) {
        var rawAlias = col0 + col1 + col2;
        if (rawAlias !== fullAccount && aliases.indexOf(rawAlias) === -1) {
          aliases.push(rawAlias);
        }
      }
    }
  }
  // 情況 2：分兩欄存放 [A:班級+座號, B:姓名] (例如 60501 | 王小明)
  else if (/^\d{4,6}$/.test(col0) && col1 !== '' && !isIdentityChecked(row[1])) {
    fullAccount = col0 + col1;
  }
  // 情況 3：A欄已是完整的帳號 (例如 60501王小明)
  else {
    fullAccount = col0;
  }

  // D欄 (索引 3)：特殊生（依照欄位內的 % 數調整目標分數標準）
  var specialRatio = (row.length > 3) ? parseSpecialPassRatio(row[3]) : null;
  // E欄 (索引 4)：管理員（具備開發者功能）
  var isRoleAdmin = (row.length > 4 && isIdentityChecked(row[4]));

  return {
    account: fullAccount,
    aliases: aliases,
    specialRatio: specialRatio,
    isAdmin: isRoleAdmin
  };
}

// =========================================
// 輔助函式：判斷字串或儲存格是否為時間戳記格式
// =========================================
function isTimestampValue(val) {
  if (!val) return false;
  if (val instanceof Date) return true;
  var s = String(val).trim();
  return /^\d{4}[\/\-]\d{1,2}[\/\-]\d{1,2}/.test(s);
}

// =========================================
// 輔助函式：計算單元第二階段短文測驗的合理最高得分
// 依照 K~T 欄實際有效短文篇數與可挖空語詞數量動態計算
// =========================================
function countUnitStoryPhase2MaxScore(sData, lessonWords, maxBlanks) {
  if (!sData || sData.length <= 1 || !lessonWords || lessonWords.length === 0) return 0;

  var stories = [];
  var maxStoryCol = Math.min(19, (sData[0] ? sData[0].length : 0) - 1);
  if (maxStoryCol < 10) return 0;

  for (var c = 10; c <= maxStoryCol; c++) {
    if (sData[1] && sData[1].length > c && sData[1][c]) {
      var plainCheck = String(sData[1][c]).replace(/^[\r\n]+|[\s]+$/g, '');
      if (plainCheck.length > 20 && plainCheck.charAt(0) !== '#') {
        if (stories.indexOf(plainCheck) === -1) stories.push(plainCheck);
      }
    }
  }

  if (stories.length === 0) {
    for (var rStory = 2; rStory < sData.length; rStory++) {
      for (var cStory = 10; cStory <= maxStoryCol; cStory++) {
        if (sData[rStory] && sData[rStory].length > cStory && sData[rStory][cStory]) {
          var extraPlain = String(sData[rStory][cStory]).replace(/^[\r\n]+|[\s]+$/g, '');
          if (extraPlain.length > 20 && extraPlain.charAt(0) !== '#') {
            if (stories.indexOf(extraPlain) === -1) stories.push(extraPlain);
          }
        }
      }
    }
  }

  if (stories.length === 0) return 0;

  var blankCounts = [];
  for (var si = 0; si < stories.length; si++) {
    var lines = String(stories[si]).split(/\r?\n/);
    var bodyLines = lines;
    var firstTrimmed = String(lines[0] || '').trim();
    if (lines.length > 1 && (/^《[^》]{1,24}》$/.test(firstTrimmed) || (firstTrimmed.length > 0 && firstTrimmed.length <= 14 && !/[，。！？；：]/.test(firstTrimmed)))) {
      bodyLines = lines.slice(1);
    }
    var bodyText = bodyLines.join('\n');
    var matchedCount = 0;
    for (var wi = 0; wi < lessonWords.length; wi++) {
      if (bodyText.indexOf(lessonWords[wi]) !== -1) {
        matchedCount++;
      }
    }
    blankCounts.push(Math.min(maxBlanks, matchedCount));
  }

  var totalBlanks = 0;
  for (var bi = 0; bi < blankCounts.length; bi++) {
    totalBlanks += blankCounts[bi];
  }
  var rounds = Math.min(5, blankCounts.length);
  if (blankCounts.length <= 5) {
    return totalBlanks * 20;
  }
  return Math.round((totalBlanks / blankCounts.length) * rounds) * 20;
}

// =========================================
// 輔助函式：讀取「排行榜」資料
// 固定標準欄位：A欄(0)=單元名稱, B欄(1)=學生姓名, C欄(2)=花費時間, D欄(3)=分數, E欄(4)=時間戳記, F欄(5)=設備資訊
// =========================================
function getLeaderboardData(ss, bypassCache) {
  if (!bypassCache) {
    var cachedLb = getCachedJson(CACHE_KEY_LB);
    if (cachedLb) return cachedLb;
  }

  if (!ss) ss = SpreadsheetApp.getActiveSpreadsheet();
  var lbSheet = ss.getSheetByName('排行榜');
  var leaderboard = [];
  if (!lbSheet || lbSheet.getLastRow() <= 1) return leaderboard;

  var data = lbSheet.getDataRange().getValues();

  for (var r = 1; r < data.length; r++) {
    var row = data[r];
    var rawUnit = row[0];
    // 略過 A 欄不小心被時間戳記覆蓋的異常資料列
    if (isTimestampValue(rawUnit)) continue;

    var unit = String(rawUnit || '').trim();
    var username = String(row[1] || '').replace(/\s+/g, '');
    var time = parseTimeSeconds(row[2]);
    var score = Number(row[3]);
    var rawTs = row.length > 4 ? row[4] : '';
    var timestamp = '';
    if (rawTs instanceof Date) {
      timestamp = Utilities.formatDate(rawTs, 'Asia/Taipei', 'yyyy/MM/dd HH:mm:ss');
    } else if (rawTs) {
      timestamp = String(rawTs).trim();
    }

    if (unit && username && !isNaN(score)) {
      leaderboard.push({
        unit: unit,
        username: username,
        score: score,
        time: time,
        timestamp: timestamp
      });
    }
  }

  // 快取排行榜 60 秒（一旦有新成績 doPost 寫入或 onEdit，會立即主動清除此快取）
  putCachedJson(CACHE_KEY_LB, leaderboard, 60);
  return leaderboard;
}

// =========================================
// 1. 處理前端 GET 讀取請求 (init / getUnit / getLeaderboard)
// =========================================
function doGet(e) {
  try {
    var params = (e && e.parameter) ? e.parameter : {};
    var action = params.action || 'init';
    var rawRefresh = params.refresh || '';
    var deepRefresh = (rawRefresh === 'deep');
    var forceRefresh = (rawRefresh === '1' || deepRefresh);

    // -----------------------------------------
    // A. 輕量化即時讀取排行榜 (action=getLeaderboard)
    // -----------------------------------------
    if (action === 'getLeaderboard') {
      var lbData = getLeaderboardData(null, forceRefresh);
      return createJsonResponse({
        version: 'v11.6',
        leaderboard: lbData
      });
    }

    // -----------------------------------------
    // B. 讀取指定單元題庫與短文 (action=getUnit)
    // -----------------------------------------
    if (action === 'getUnit') {
      var unitName = params.unitName;
      if (!unitName) {
        return createJsonResponse({ error: '未提供單元名稱 (unitName)' });
      }

      var unitCacheKey = CACHE_KEY_UNIT_PREFIX + unitName;
      if (forceRefresh) {
        removeCacheKeys([unitCacheKey, CACHE_KEY_INIT_META]);
      } else {
        var cachedUnit = getCachedJson(unitCacheKey);
        if (cachedUnit) {
          return createJsonResponse(cachedUnit);
        }
      }

      var ss = SpreadsheetApp.getActiveSpreadsheet();
      var sheet = ss.getSheetByName(unitName);
      if (!sheet) {
        return createJsonResponse({ error: '找不到指定的單元工作表：' + unitName });
      }

      var lastRow = sheet.getLastRow();
      var lastCol = sheet.getLastColumn();
      if (lastRow <= 1 || lastCol === 0) {
        var emptyStories = {};
        emptyStories[unitName] = [];
        return createJsonResponse({
          version: 'v11.6',
          unitName: unitName,
          words: [],
          stories: emptyStories
        });
      }

      var range = sheet.getDataRange();
      var data = range.getValues();
      var backgrounds = range.getBackgrounds();
      var fontColors = range.getFontColors();

      // 針對文字欄位安全讀取 RichTextValues，保留儲存格內的專名號底線格式
      var storyRichData = null;
      if (lastRow >= 2 && lastCol >= 11) {
        try {
          storyRichData = sheet.getRange(1, 11, lastRow, Math.min(10, lastCol - 10)).getRichTextValues();
        } catch (rtErr) {
          storyRichData = null;
        }
      }

      var words = [];
      var storiesForUnit = [];

      if (data.length > 1) {
        var headers = data[0];

        // 1. 讀取題庫短文 (K 到 T 欄，欄位索引 10 到 19)
        var maxStoryCol = Math.min(19, lastCol - 1);
        for (var c = 10; c <= maxStoryCol; c++) {
          if (data[1] && data[1].length > c && data[1][c]) {
            var plainCheck = String(data[1][c]).replace(/^[\r\n]+|[\s]+$/g, '');
            if (plainCheck.length > 20 && plainCheck.charAt(0) !== '#') {
              var richVal = null;
              if (storyRichData && storyRichData[1] && storyRichData[1].length > (c - 10)) {
                richVal = storyRichData[1][c - 10];
              }
              if (!richVal) {
                try {
                  richVal = sheet.getRange(2, c + 1).getRichTextValue();
                } catch (e1) {}
              }
              var cellText = extractStoryWithFormatting(richVal, data[1][c]);
              if (storiesForUnit.indexOf(cellText) === -1) {
                storiesForUnit.push(cellText);
              }
            }
          }
        }

        // 若第 2 列 K~T 欄沒有讀到短文，向下檢查同欄位其他列是否存放短文
        if (storiesForUnit.length === 0) {
          for (var rStory = 2; rStory < data.length; rStory++) {
            for (var cStory = 10; cStory <= maxStoryCol; cStory++) {
              if (data[rStory] && data[rStory].length > cStory && data[rStory][cStory]) {
                var extraPlain = String(data[rStory][cStory]).replace(/^[\r\n]+|[\s]+$/g, '');
                if (extraPlain.length > 20 && extraPlain.charAt(0) !== '#') {
                  var extraRich = null;
                  if (storyRichData && storyRichData[rStory] && storyRichData[rStory].length > (cStory - 10)) {
                    extraRich = storyRichData[rStory][cStory - 10];
                  }
                  if (!extraRich) {
                    try {
                      extraRich = sheet.getRange(rStory + 1, cStory + 1).getRichTextValue();
                    } catch (e2) {}
                  }
                  var extraText = extractStoryWithFormatting(extraRich, data[rStory][cStory]);
                  if (storiesForUnit.indexOf(extraText) === -1) {
                    storiesForUnit.push(extraText);
                  }
                }
              }
            }
          }
        }

        // 找出選項 1~3 的欄位索引（供顏色標記自動判斷正確答案使用）
        var optCols = [-1, -1, -1];
        for (var hIdx = 0; hIdx < headers.length; hIdx++) {
          var hClean = String(headers[hIdx]).replace(/\s+/g, '');
          if (hClean.indexOf('選項1') !== -1 || hClean.indexOf('選項一') !== -1) optCols[0] = hIdx;
          if (hClean.indexOf('選項2') !== -1 || hClean.indexOf('選項二') !== -1) optCols[1] = hIdx;
          if (hClean.indexOf('選項3') !== -1 || hClean.indexOf('選項三') !== -1) optCols[2] = hIdx;
        }

        // 2. 讀取該課語詞題庫 (第 2 列起，直到最後一列)
        for (var r = 1; r < data.length; r++) {
          var row = data[r];
          var wordObj = {};
          var hasWord = false;

          for (var col = 0; col < Math.min(headers.length, 10); col++) {
            var key = String(headers[col] || ('col_' + col)).trim();
            if (!key) continue;
            wordObj[key] = row[col];
            if ((key.indexOf('語詞') !== -1 || key.indexOf('單字') !== -1 || key.indexOf('成語') !== -1 || col === 0) && String(row[col]).trim() !== '') {
              hasWord = true;
            }
          }

          if (hasWord) {
            var optEntries = [];
            for (var o = 0; o < 3; o++) {
              var cIdx = optCols[o];
              if (cIdx !== -1 && String(row[cIdx] || '').trim() !== '') {
                var bg = String(backgrounds[r][cIdx] || '#ffffff').toLowerCase();
                var fc = String(fontColors[r][cIdx] || '#000000').toLowerCase();
                optEntries.push({ idx: o, bg: bg, fc: fc, sig: bg + '|' + fc });
              }
            }
            if (optEntries.length >= 3) {
              var sigCounts = {};
              for (var oe = 0; oe < optEntries.length; oe++) {
                sigCounts[optEntries[oe].sig] = (sigCounts[optEntries[oe].sig] || 0) + 1;
              }
              var uniqueEntries = [];
              for (var ue = 0; ue < optEntries.length; ue++) {
                if (sigCounts[optEntries[ue].sig] === 1) {
                  uniqueEntries.push(optEntries[ue]);
                }
              }
              if (uniqueEntries.length === 1 && Object.keys(sigCounts).length === 2) {
                wordObj['computedCorrectIndex'] = uniqueEntries[0].idx;
              }
            } else if (optEntries.length === 2 && optEntries[0].sig !== optEntries[1].sig) {
              var defaultFonts = ['#000000', 'black', '#222222', '#333333', '#434343', '#202124'];
              for (var pe = 0; pe < optEntries.length; pe++) {
                var ent = optEntries[pe];
                var hasCustomBg = (ent.bg !== '#ffffff' && ent.bg !== 'white');
                var hasCustomFc = (defaultFonts.indexOf(ent.fc) === -1);
                if (hasCustomBg || hasCustomFc) {
                  wordObj['computedCorrectIndex'] = ent.idx;
                  break;
                }
              }
            }
            words.push(wordObj);
          }
        }
      }

      var storiesMap = {};
      storiesMap[unitName] = storiesForUnit;

      var unitResponseObj = {
        version: 'v11.6',
        unitName: unitName,
        words: words,
        stories: storiesMap
      };

      // 將單元題庫預設快取設為 60 秒（搭配 onEdit 編輯即時清快取）
      putCachedJson(unitCacheKey, unitResponseObj, 60);

      return createJsonResponse(unitResponseObj);
    }

    // -----------------------------------------
    // C. 大廳初始化資料讀取 (action=init)
    // -----------------------------------------
    var metaObj = (!forceRefresh) ? getCachedJson(CACHE_KEY_INIT_META) : null;
    var ssInit = null;

    if (!metaObj) {
      ssInit = SpreadsheetApp.getActiveSpreadsheet();
      var unitSettings = getUnitSettingsMap(ssInit);
      var hiddenMap = unitSettings.hiddenMap;
      var orderMap = unitSettings.orderMap;
      var unitStats = deepRefresh ? {} : getUnitStatsProps();
      var statsDirty = deepRefresh;
      var seenSheets = {};
      var sheets = ssInit.getSheets();
      var rawUnits = [];

      for (var i = 0; i < sheets.length; i++) {
        var s = sheets[i];
        var sheetName = s.getName();

        if (SYSTEM_SHEETS.indexOf(sheetName) !== -1) {
          continue;
        }
        seenSheets[sheetName] = true;

        var st = unitStats[sheetName];
        if (!st || typeof st.wordCount !== 'number') {
          st = computeSingleUnitStats(s, sheetName);
          if (st && st.wordCount > 0) {
            unitStats[sheetName] = st;
            statsDirty = true;
          }
        }

        if (st && st.wordCount > 0) {
          var sortKey = (orderMap[sheetName] !== undefined) ? orderMap[sheetName] : (10000 + i);
          rawUnits.push({
            unit: {
              name: sheetName,
              wordCount: st.wordCount,
              totalChars: st.totalChars,
              maxScore: st.maxScore,
              visible: !hiddenMap[sheetName]
            },
            sortKey: sortKey,
            tabIdx: i
          });
        }
      }

      for (var sk in unitStats) {
        if (Object.prototype.hasOwnProperty.call(unitStats, sk) && !seenSheets[sk]) {
          delete unitStats[sk];
          statsDirty = true;
        }
      }
      if (statsDirty) {
        saveUnitStatsProps(unitStats);
      }

      rawUnits.sort(function(a, b) {
        if (a.sortKey !== b.sortKey) return a.sortKey - b.sortKey;
        return a.tabIdx - b.tabIdx;
      });
      var units = [];
      for (var ui = 0; ui < rawUnits.length; ui++) {
        units.push(rawUnits[ui].unit);
      }

      var accountsMeta = getStudentAccountsMeta(ssInit);

      metaObj = {
        units: units,
        hiddenUnits: Object.keys(hiddenMap),
        whitelist: accountsMeta.whitelist,
        adminList: accountsMeta.adminList,
        customTargetUsers: accountsMeta.customTargetUsers,
        customTargetRatios: accountsMeta.customTargetRatios
      };

      putCachedJson(CACHE_KEY_INIT_META, metaObj, 300);
    }

    var leaderboardData = getLeaderboardData(ssInit, forceRefresh);

    return createJsonResponse({
      version: 'v11.6',
      units: metaObj.units,
      hiddenUnits: metaObj.hiddenUnits || [],
      leaderboard: leaderboardData,
      whitelist: metaObj.whitelist,
      adminList: metaObj.adminList,
      customTargetUsers: metaObj.customTargetUsers || [],
      customTargetRatios: metaObj.customTargetRatios || {}
    });

  } catch (err) {
    return createJsonResponse({
      error: err.toString()
    });
  }
}

// =========================================
// 2. 處理前端 POST 請求 (同單元、同學生唯一最佳紀錄制 Upsert)
// 強制對應：
// A欄(1)=單元名稱, B欄(2)=學生姓名, C欄(3)=花費時間, D欄(4)=分數, E欄(5)=時間戳記, F欄(6)=設備資訊
// =========================================
function doPost(e) {
  var lock = LockService.getScriptLock();
  try {
    lock.waitLock(10000);

    var postContent = (e && e.postData && e.postData.contents) ? e.postData.contents : '{}';
    var payload = JSON.parse(postContent);
    var action = payload.action || 'saveScore';

    if (action === 'saveScore') {
      var ss = SpreadsheetApp.getActiveSpreadsheet();
      var lbSheet = ss.getSheetByName('排行榜');

      if (!lbSheet) {
        lbSheet = ss.insertSheet('排行榜');
        lbSheet.getRange(1, 1, 1, 6).setValues([['單元名稱', '學生姓名', '花費時間', '分數', '時間戳記', '設備資訊']]);
      } else if (lbSheet.getLastRow() === 0) {
        lbSheet.getRange(1, 1, 1, 6).setValues([['單元名稱', '學生姓名', '花費時間', '分數', '時間戳記', '設備資訊']]);
      }

      var unitName = String(payload.unitName || '').trim();
      var username = String(payload.username || '').replace(/\s+/g, '');
      var score = Number(payload.score) || 0;
      var time = parseTimeSeconds(payload.time);
      var timestamp = String(payload.timestamp || Utilities.formatDate(new Date(), 'Asia/Taipei', 'yyyy/MM/dd HH:mm:ss'));
      var device = String(payload.device || '');

      // 嚴格鎖定 A~F 六欄結構：[A:單元名稱, B:學生姓名, C:花費時間, D:分數, E:時間戳記, F:設備資訊]
      var rowValues = [unitName, username, time, score, timestamp, device];
      var foundExisting = false;
      var updated = false;

      if (lbSheet.getLastRow() > 1) {
        var allRows = lbSheet.getDataRange().getValues();
        for (var r = allRows.length - 1; r >= 1; r--) {
          var rawCellA = allRows[r][0];
          var rowUnit = String(rawCellA || '').trim();
          var rowUser = String(allRows[r][1] || '').replace(/\s+/g, '');
          var rawCellE = allRows[r].length > 4 ? allRows[r][4] : '';

          var isSameUnitRow = (rowUnit === unitName && rowUser === username);
          var isCorruptedRow = (rowUser === username && isTimestampValue(rawCellA) && String(rawCellE || '').trim() === '');

          if (isSameUnitRow || isCorruptedRow) {
            foundExisting = true;
            var prevTime = parseTimeSeconds(allRows[r][2]);
            var prevScore = Number(allRows[r][3]) || 0;

            // 若本次分數更高，或同分但時間更快（或為損毀待修復列），則更新該列
            if (score > prevScore || (score === prevScore && time < prevTime) || isCorruptedRow) {
              var targetRowIdx = r + 1;
              lbSheet.getRange(targetRowIdx, 1, 1, 6).setValues([rowValues]);
              updated = true;
            }
            break;
          }
        }
      }

      if (!foundExisting) {
        var nextRowIdx = lbSheet.getLastRow() + 1;
        lbSheet.getRange(nextRowIdx, 1, 1, 6).setValues([rowValues]);
        updated = true;
      }

      SpreadsheetApp.flush();
      removeCacheKeys([CACHE_KEY_LB]);

      return createJsonResponse({
        status: 'success',
        version: 'v11.6',
        updated: updated,
        foundExisting: foundExisting
      });
    }

    if (action === 'setUnitVisibility') {
      var targetUnit = String(payload.unitName || '').trim();
      var actor = String(payload.username || '').replace(/\s+/g, '');
      var nextVisible = (payload.visible !== false && payload.visible !== 'false' && payload.visible !== 0 && payload.visible !== '0');

      var ssVis = SpreadsheetApp.getActiveSpreadsheet();
      var accMeta = getStudentAccountsMeta(ssVis);
      if (accMeta.adminList.indexOf(actor) === -1) {
        return createJsonResponse({
          status: 'error',
          error: '無管理員權限，拒絕修改單元顯示狀態'
        });
      }
      if (!targetUnit || SYSTEM_SHEETS.indexOf(targetUnit) !== -1 || !ssVis.getSheetByName(targetUnit)) {
        return createJsonResponse({
          status: 'error',
          error: '找不到指定的有效單元工作表：' + targetUnit
        });
      }

      setUnitVisibilityInSheet(ssVis, targetUnit, nextVisible, actor);

      return createJsonResponse({
        status: 'success',
        version: 'v11.6',
        unitName: targetUnit,
        visible: nextVisible
      });
    }

    if (action === 'setUnitOrder') {
      var orderActor = String(payload.username || '').replace(/\s+/g, '');
      var rawOrder = payload.order;

      var ssOrder = SpreadsheetApp.getActiveSpreadsheet();
      var accMetaOrder = getStudentAccountsMeta(ssOrder);
      if (accMetaOrder.adminList.indexOf(orderActor) === -1) {
        return createJsonResponse({
          status: 'error',
          error: '無管理員權限，拒絕調整單元排序'
        });
      }
      if (!rawOrder || Object.prototype.toString.call(rawOrder) !== '[object Array]') {
        return createJsonResponse({
          status: 'error',
          error: '無效的單元排序格式'
        });
      }

      var validOrder = [];
      for (var oi = 0; oi < rawOrder.length; oi++) {
        var uName = String(rawOrder[oi] || '').trim();
        if (!uName || SYSTEM_SHEETS.indexOf(uName) !== -1) continue;
        if (!ssOrder.getSheetByName(uName)) continue;
        if (validOrder.indexOf(uName) === -1) {
          validOrder.push(uName);
        }
      }
      if (validOrder.length === 0) {
        return createJsonResponse({
          status: 'error',
          error: '未包含任何有效的單元工作表名稱'
        });
      }

      var savedOrder = setUnitOrderInSheet(ssOrder, validOrder, orderActor);

      return createJsonResponse({
        status: 'success',
        version: 'v11.6',
        order: savedOrder
      });
    }

    return createJsonResponse({ error: '未知的請求動作：' + action });

  } catch (err) {
    return createJsonResponse({
      status: 'error',
      error: err.toString()
    });
  } finally {
    try {
      lock.releaseLock();
    } catch (lockErr) {}
  }
}

// =========================================
// 3. 處理 JSON 輸出封裝
// =========================================
function doOptions(e) {
  return ContentService.createTextOutput('').setMimeType(ContentService.MimeType.TEXT);
}

function createJsonResponse(obj) {
  return ContentService.createTextOutput(JSON.stringify(obj))
    .setMimeType(ContentService.MimeType.JSON);
}

// =========================================
// 4. 系統「學生名單」與「設定（單元顯示狀態）」輔助函式
// =========================================
function getStudentAccountsMeta(ss) {
  var whitelist = [];
  var adminList = [];
  var customTargetUsers = [];
  var customTargetRatios = {};
  var studentSheet = ss.getSheetByName('學生名單');

  if (studentSheet && studentSheet.getLastRow() >= 1) {
    var stData = studentSheet.getDataRange().getValues();
    for (var stRow = 0; stRow < stData.length; stRow++) {
      var firstCell = String(stData[stRow][0] || '').replace(/\s+/g, '');
      if (!firstCell) continue;
      if (stRow === 0 && (firstCell.indexOf('班級') !== -1 || firstCell.indexOf('帳號') !== -1 || firstCell.indexOf('姓名') !== -1 || firstCell.indexOf('學生') !== -1 || firstCell.indexOf('名單') !== -1 || firstCell.indexOf('編號') !== -1)) {
        continue;
      }

      var parsed = parseAccountRow(stData[stRow]);
      if (!parsed.account) continue;

      var accountKeys = [parsed.account];
      if (parsed.aliases && parsed.aliases.length > 0) {
        for (var ak = 0; ak < parsed.aliases.length; ak++) {
          if (accountKeys.indexOf(parsed.aliases[ak]) === -1) {
            accountKeys.push(parsed.aliases[ak]);
          }
        }
      }

      for (var ai = 0; ai < accountKeys.length; ai++) {
        var key = accountKeys[ai];
        if (whitelist.indexOf(key) === -1) {
          whitelist.push(key);
        }
        if (parsed.specialRatio !== null) {
          customTargetRatios[key] = parsed.specialRatio;
          if (customTargetUsers.indexOf(key) === -1) {
            customTargetUsers.push(key);
          }
        }
        if (parsed.isAdmin && adminList.indexOf(key) === -1) {
          adminList.push(key);
        }
      }
    }
  }

  return {
    whitelist: whitelist,
    adminList: adminList,
    customTargetUsers: customTargetUsers,
    customTargetRatios: customTargetRatios
  };
}

function getUnitSettingsMap(ss) {
  var hiddenMap = {};
  var orderMap = {};
  if (!ss) return { hiddenMap: hiddenMap, orderMap: orderMap };
  var settingsSheet = ss.getSheetByName('設定');
  if (!settingsSheet || settingsSheet.getLastRow() <= 1) {
    return { hiddenMap: hiddenMap, orderMap: orderMap };
  }

  var vals = settingsSheet.getDataRange().getValues();
  for (var r = 1; r < vals.length; r++) {
    var uName = String(vals[r][0] || '').trim();
    if (!uName) continue;
    var rawFlag = String(vals[r][1] || '').trim().toLowerCase();
    if (rawFlag === '隱藏' || rawFlag === '否' || rawFlag === 'false' || rawFlag === '0' || rawFlag === 'hidden') {
      hiddenMap[uName] = true;
    }
    if (vals[r].length > 4 && vals[r][4] !== '' && vals[r][4] !== null && vals[r][4] !== undefined) {
      var ord = parseInt(String(vals[r][4]).trim(), 10);
      if (!isNaN(ord) && ord > 0) {
        orderMap[uName] = ord;
      }
    }
  }
  return { hiddenMap: hiddenMap, orderMap: orderMap };
}

function getHiddenUnitsMap(ss) {
  return getUnitSettingsMap(ss).hiddenMap;
}

function setUnitVisibilityInSheet(ss, unitName, visible, actor) {
  var settingsSheet = ss.getSheetByName('設定');
  if (!settingsSheet) {
    settingsSheet = ss.insertSheet('設定');
  }
  if (settingsSheet.getLastRow() === 0) {
    settingsSheet.getRange(1, 1, 1, 5).setValues([['單元名稱', '是否顯示', '最後更新時間', '更新者', '排序']]);
    settingsSheet.setFrozenRows(1);
  }

  var nowStr = Utilities.formatDate(new Date(), 'Asia/Taipei', 'yyyy/MM/dd HH:mm:ss');
  var statusLabel = visible ? '顯示' : '隱藏';
  var rowVals = [unitName, statusLabel, nowStr, actor || 'system'];
  var lastRow = settingsSheet.getLastRow();
  var updated = false;

  if (lastRow >= 2) {
    var rows = settingsSheet.getRange(2, 1, lastRow - 1, 1).getValues();
    for (var r = 0; r < rows.length; r++) {
      if (String(rows[r][0] || '').trim() === unitName) {
        // 僅更新 A~D 欄，保留 E 欄的既有排序值
        settingsSheet.getRange(r + 2, 1, 1, 4).setValues([rowVals]);
        updated = true;
        break;
      }
    }
  }
  if (!updated) {
    settingsSheet.getRange(lastRow + 1, 1, 1, 4).setValues([rowVals]);
  }

  SpreadsheetApp.flush();
  removeCacheKeys([CACHE_KEY_INIT_META]);
}

function setUnitOrderInSheet(ss, validOrder, actor) {
  var settingsSheet = ss.getSheetByName('設定');
  if (!settingsSheet) {
    settingsSheet = ss.insertSheet('設定');
  }
  var headers = ['單元名稱', '是否顯示', '最後更新時間', '更新者', '排序'];
  if (settingsSheet.getLastRow() === 0) {
    settingsSheet.getRange(1, 1, 1, 5).setValues([headers]);
    settingsSheet.setFrozenRows(1);
  } else if (settingsSheet.getLastColumn() < 5 || String(settingsSheet.getRange(1, 5).getValue() || '').trim() !== '排序') {
    settingsSheet.getRange(1, 1, 1, 5).setValues([headers]);
    settingsSheet.setFrozenRows(1);
  }

  var nowStr = Utilities.formatDate(new Date(), 'Asia/Taipei', 'yyyy/MM/dd HH:mm:ss');
  var actorLabel = actor || 'system';
  var existingRowMap = {};
  var existingVisMap = {};
  var lastRow = settingsSheet.getLastRow();

  if (lastRow >= 2) {
    var existingVals = settingsSheet.getRange(2, 1, lastRow - 1, Math.max(2, settingsSheet.getLastColumn())).getValues();
    for (var r = 0; r < existingVals.length; r++) {
      var name = String(existingVals[r][0] || '').trim();
      if (!name) continue;
      if (existingRowMap[name] === undefined) {
        existingRowMap[name] = r + 2;
        var visStr = String(existingVals[r][1] || '').trim();
        existingVisMap[name] = visStr || '顯示';
      }
    }
  }

  var finalOrder = validOrder.slice();
  var sheets = ss.getSheets();
  for (var si = 0; si < sheets.length; si++) {
    var sh = sheets[si];
    var shName = sh.getName();
    if (SYSTEM_SHEETS.indexOf(shName) !== -1) continue;
    if (sh.getLastRow() <= 1 || sh.getLastColumn() === 0) continue;
    if (finalOrder.indexOf(shName) === -1) {
      finalOrder.push(shName);
    }
  }

  var rowsToAppend = [];
  for (var i = 0; i < finalOrder.length; i++) {
    var uName = finalOrder[i];
    var orderNum = i + 1;
    var visLabel = existingVisMap[uName] || '顯示';
    var rowVals = [uName, visLabel, nowStr, actorLabel, orderNum];
    if (existingRowMap[uName] !== undefined) {
      settingsSheet.getRange(existingRowMap[uName], 1, 1, 5).setValues([rowVals]);
    } else {
      rowsToAppend.push(rowVals);
    }
  }

  if (rowsToAppend.length > 0) {
    var appendStart = Math.max(2, settingsSheet.getLastRow() + 1);
    settingsSheet.getRange(appendStart, 1, rowsToAppend.length, 5).setValues(rowsToAppend);
  }

  SpreadsheetApp.flush();
  removeCacheKeys([CACHE_KEY_INIT_META]);
  return finalOrder;
}
