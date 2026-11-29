-- ============================================================================
-- 通用 Pandoc 3.x Lua Filter for 课程讲义 (engine/latex/filters.lua)
--
-- 零课程硬编码：支持通过 Pandoc metadata (-M) 注入课程配置：
--   - captionpattern    : 从图片路径提取默认图注的 Lua pattern（默认匹配全角括号内“第…节/讲”）
--   - extraexamplekeys  : 逗号分隔的额外 examplebox 触发词
--
-- 核心功能：
--   1. BlockQuote -> 语义分类彩色 tcolorbox (rigorbox / warnbox / examplebox / notebox)
--   2. 板书原图 -> 非浮动原位居中带框 boardfig（自动 URL 解码中文/括号路径）
--   3. 智能表格引擎 -> 紧凑表(tabular+adjustbox) / 内容加权纵版 longtable / 宽表自动横置 landscape
--   4. 独立顶层 $$\begin{aligned}...\end{aligned}$$ -> \begin{align*}...\end{align*}（允许跨页断行）
--   5. CodeBlock -> 盒装 Verbatim（支持中文与 Unicode 框线图）
--   6. [待核实 @MM:SS：...] -> 醒目 \pendingnote{...}
--   7. 过滤紧贴标题前的 HorizontalRule，避免 longtable 幽灵表头及孤立标题
-- ============================================================================

local utils = require('pandoc.utils')

-- 运行时可被 Meta() 覆盖的默认配置
local CAPTION_PATTERN = '（(第.-小?节)）'
local EXAMPLE_KEYS = { '例题', '案例', '历史', '物理前沿', '物理与实际', '应用背景', '实验' }

-- ---- 工具函数 ----

local function urldecode(s)
  return (s:gsub('%%(%x%x)', function(hex)
    return string.char(tonumber(hex, 16))
  end))
end

local function trim(s)
  -- 严禁使用 %s：在 macOS UTF-8 locale 下 Lua 的 %s 会匹配字节 0xA0，
  -- 导致 UTF-8 末字节为 0xA0 的汉字（如“章”“造”）被截断为 U+FFFD！
  return (s:gsub('^[ \t\r\n]+', ''):gsub('[ \t\r\n]+$', ''))
end

local function latex_escape(s)
  local map = {
    ['\\'] = '\\textbackslash{}',
    ['{'] = '\\{',
    ['}'] = '\\}',
    ['$'] = '\\$',
    ['&'] = '\\&',
    ['#'] = '\\#',
    ['%'] = '\\%',
    ['_'] = '\\_',
    ['^'] = '\\textasciicircum{}',
    ['~'] = '\\textasciitilde{}',
  }
  return (s:gsub('[\\{}$&#%%_^~]', map))
end

-- 粗略估算单元格视觉宽度（中文权重 1.75，剥离 LaTeX 宏名以防公式长度被高估）
local function visual_width(blocks)
  local s = utils.stringify(blocks)
  s = s:gsub('\\mathrm[ \t]*{([^}]*)}', '%1')
  s = s:gsub('\\mathbf[ \t]*{([^}]*)}', '%1')
  s = s:gsub('\\mathbb[ \t]*{([^}]*)}', '%1')
  s = s:gsub('\\mathcal[ \t]*{([^}]*)}', '%1')
  s = s:gsub('\\text[ \t]*{([^}]*)}', '%1')
  s = s:gsub('\\operatorname[ \t]*{([^}]*)}', '%1')
  s = s:gsub('\\dfrac', '\\f')
  s = s:gsub('\\frac', '\\f')
  s = s:gsub('\\binom', '\\b')
  s = s:gsub('\\left', '')
  s = s:gsub('\\right', '')
  s = s:gsub('\\dots', '...')
  s = s:gsub('\\cdots', '...')
  s = s:gsub('\\min', 'min')
  s = s:gsub('\\max', 'max')
  s = s:gsub('\\[a-zA-Z]+', 'XX')
  s = s:gsub('[{}^_$]', '')
  local w = 0
  local i = 1
  local n = #s
  while i <= n do
    local b = s:byte(i)
    if b >= 224 and b < 240 then
      w = w + 1.75
      i = i + 3
    elseif b >= 240 then
      w = w + 2.0
      i = i + 4
    elseif b >= 192 then
      w = w + 1.0
      i = i + 2
    else
      w = w + 0.9
      i = i + 1
    end
  end
  return w
end

-- ---- 0. 读取 Pandoc Metadata 配置（先于所有块过滤器执行）----

local function handle_meta(meta)
  if meta.captionpattern then
    local pat = trim(utils.stringify(meta.captionpattern))
    if pat ~= '' then
      CAPTION_PATTERN = pat
    end
  end
  if meta.extraexamplekeys then
    local raw = trim(utils.stringify(meta.extraexamplekeys))
    if raw ~= '' then
      for item in raw:gmatch('[^,]+') do
        local k = trim(item)
        if k ~= '' then
          table.insert(EXAMPLE_KEYS, k)
        end
      end
    end
  end
  return meta
end

-- ---- 1. 语义引用块分类 -> tcolorbox ----

local function classify_blockquote(el)
  local first_text = ''
  if el.content and #el.content > 0 then
    first_text = utils.stringify(el.content[1])
  end
  local head = first_text:sub(1, 90)
  local colon_pos = head:find('：') or head:find(':')
  local lead = colon_pos and head:sub(1, colon_pos) or head

  local rigor_keys = { '严谨性补注', '严谨', '勘误', '边界', '严格说明', '严格性' }
  for _, k in ipairs(rigor_keys) do
    if lead:find(k, 1, true) then
      return 'rigorbox'
    end
  end

  local warn_keys = { '易错', '陷阱', '审题', '警示', '切忌', '勿把', '误区', '警惕', '反例' }
  for _, k in ipairs(warn_keys) do
    if lead:find(k, 1, true) then
      return 'warnbox'
    end
  end

  for _, k in ipairs(EXAMPLE_KEYS) do
    if lead:find(k, 1, true) then
      return 'examplebox'
    end
  end

  return 'notebox'
end

local function handle_blockquote(el)
  local env = classify_blockquote(el)
  local out = { pandoc.RawBlock('latex', '\\begin{' .. env .. '}') }
  for _, blk in ipairs(el.content) do
    table.insert(out, blk)
  end
  table.insert(out, pandoc.RawBlock('latex', '\\end{' .. env .. '}'))
  return out
end

-- ---- 2. 板书截图 -> 非浮动原位居中带框 boardfig ----

local function render_caption_latex(blocks)
  local ok, opts = pcall(pandoc.WriterOptions, { wrap_text = 'wrap-none' })
  local s
  if ok and opts then
    s = pandoc.write(pandoc.Pandoc(blocks), 'latex', opts)
  else
    s = pandoc.write(pandoc.Pandoc(blocks), 'latex')
  end
  s = trim(s)
  s = s:gsub('\n\n+', ' ')
  s = s:gsub('\n', ' ')
  return s
end

local function render_board_image(img, caption_blocks)
  local src = urldecode(img.src)
  local cap_tex = ''
  if img.caption and trim(utils.stringify(img.caption)) ~= '' then
    cap_tex = render_caption_latex({ pandoc.Plain(img.caption) })
  elseif caption_blocks and #caption_blocks > 0 and trim(utils.stringify(caption_blocks)) ~= '' then
    cap_tex = render_caption_latex(caption_blocks)
  else
    local ok, sec = pcall(string.match, src, CAPTION_PATTERN)
    local fallback
    if ok and sec and sec ~= '' then
      fallback = '板书示意图（' .. sec .. '）'
    else
      fallback = '板书示意图'
    end
    cap_tex = latex_escape(fallback)
  end
  local tex = table.concat({
    '\\begin{boardfig}{' .. cap_tex .. '}',
    '\\fcolorbox{frameborder}{white}{\\includegraphics[max width=0.86\\linewidth,max height=0.38\\textheight,keepaspectratio]{' .. src .. '}}',
    '\\end{boardfig}'
  }, '\n')
  return pandoc.RawBlock('latex', tex)
end

local function handle_figure(el)
  if #el.content == 1 then
    local blk = el.content[1]
    if (blk.t == 'Plain' or blk.t == 'Para') and #blk.content == 1 and blk.content[1].t == 'Image' then
      local img = blk.content[1]
      local caption_blocks = (el.caption and el.caption.long and #el.caption.long > 0) and el.caption.long or nil
      return render_board_image(img, caption_blocks)
    end
  end
  return el
end

-- ---- 3. 独立 Para：板书单图 / 顶层 aligned->align* / 超宽矩阵公式自适应缩放 ----

local function make_autofit_display_math(body)
  return pandoc.RawBlock(
    'latex',
    '\\begin{center}\n\\begin{adjustbox}{max width=\\linewidth}\n$\\displaystyle ' .. body .. '$\n\\end{adjustbox}\n\\end{center}'
  )
end

local function handle_para(el)
  if #el.content == 1 then
    local item = el.content[1]
    if item.t == 'Image' then
      return render_board_image(item)
    end
    if item.t == 'Math' and item.mathtype == 'DisplayMath' then
      local body = trim(item.text)
      local inner = body:match('^\\begin{aligned}(.-)\\end{aligned}$')
      if inner
         and not inner:match('^[ \t\r\n]*%[')
         and not inner:find('\\begin{aligned}', 1, true)
         and not inner:find('\\end{aligned}', 1, true)
      then
        inner = trim(inner)
        local max_len = 0
        local line_cnt = 0
        for line in (inner .. '\n'):gmatch('(.-)\n') do
          line_cnt = line_cnt + 1
          if #line > max_len then max_len = #line end
        end
        if max_len >= 200 and line_cnt <= 9 then
          return make_autofit_display_math(body)
        end
        return pandoc.RawBlock('latex', '\\begin{align*}\n' .. inner .. '\n\\end{align*}')
      end
      local has_matrix = body:find('\\begin{pmatrix}', 1, true)
                      or body:find('\\begin{bmatrix}', 1, true)
                      or body:find('\\begin{vmatrix}', 1, true)
                      or body:find('\\begin{array}', 1, true)
      if has_matrix or #body >= 145 then
        return make_autofit_display_math(body)
      end
    end
  end
  return el
end

-- ---- 4. 智能表格引擎 ----

local function render_cell_latex(cell)
  local s = pandoc.write(pandoc.Pandoc(cell.contents), 'latex')
  s = trim(s)
  s = s:gsub('\n\n+', ' \\newline ')
  s = s:gsub('\n', ' ')
  return s
end

local function align_char(al)
  if al == 'AlignCenter' then return 'c'
  elseif al == 'AlignRight' then return 'r'
  else return 'l' end
end

local function align_cmd(al)
  if al == 'AlignCenter' then return '\\centering\\arraybackslash'
  elseif al == 'AlignRight' then return '\\raggedleft\\arraybackslash'
  else return '\\raggedright\\arraybackslash' end
end

local function handle_table(tbl)
  local ncols = #tbl.colspecs
  if ncols == 0 then return tbl end

  local head_rows = tbl.head and tbl.head.rows or {}
  local body_rows = {}
  for _, tb in ipairs(tbl.bodies or {}) do
    for _, r in ipairs(tb.body or {}) do
      table.insert(body_rows, r)
    end
  end
  local nrows = #body_rows

  local col_max = {}
  local col_sum = {}
  local col_cnt = {}
  local overall_max = 0
  for j = 1, ncols do
    col_max[j] = 4.0
    col_sum[j] = 0.0
    col_cnt[j] = 0
  end

  local function measure_rows(rows)
    for _, r in ipairs(rows) do
      for j, cell in ipairs(r.cells) do
        if j <= ncols then
          local w = visual_width(cell.contents)
          if w > col_max[j] then col_max[j] = w end
          if w > overall_max then overall_max = w end
          col_sum[j] = col_sum[j] + w
          col_cnt[j] = col_cnt[j] + 1
        end
      end
    end
  end
  measure_rows(head_rows)
  measure_rows(body_rows)

  local function format_row(row, is_header)
    local cells_tex = {}
    for j = 1, ncols do
      local cell = row.cells[j]
      local txt = cell and render_cell_latex(cell) or ''
      if is_header and txt ~= '' then
        txt = '\\textbf{\\color{accentblue}' .. txt .. '}'
      end
      table.insert(cells_tex, txt)
    end
    return table.concat(cells_tex, ' & ') .. ' \\\\'
  end

  local head_tex = {}
  for _, r in ipairs(head_rows) do
    table.insert(head_tex, format_row(r, true))
  end
  local body_tex = {}
  for _, r in ipairs(body_rows) do
    table.insert(body_tex, format_row(r, false))
  end

  -- 情况 A：紧凑行内表 / 矩阵表
  if nrows <= 6 and overall_max <= 48 and ncols <= 7 then
    local spec_parts = {}
    for j = 1, ncols do
      table.insert(spec_parts, align_char(tbl.colspecs[j][1]))
    end
    local colspec = table.concat(spec_parts, '')
    local fontsize = (ncols >= 6) and '\\small' or '\\normalsize'

    local lines = {
      '\\begin{center}',
      '{' .. fontsize,
      '\\setlength{\\aboverulesep}{0pt}\\setlength{\\belowrulesep}{0pt}',
      '\\setlength{\\extrarowheight}{3.5pt}',
      '\\renewcommand{\\arraystretch}{1.58}',
      '\\begin{adjustbox}{max width=\\linewidth}',
      '\\begin{tabular}{' .. colspec .. '}',
      '\\toprule',
    }
    for _, h in ipairs(head_tex) do
      table.insert(lines, '\\rowcolor{tablehead} ' .. h)
    end
    if #head_tex > 0 then
      table.insert(lines, '\\midrule')
    end
    for idx, b in ipairs(body_tex) do
      if idx % 2 == 0 and nrows >= 3 then
        table.insert(lines, '\\rowcolor{tablerowalt} ' .. b)
      else
        table.insert(lines, b)
      end
    end
    table.insert(lines, '\\bottomrule')
    table.insert(lines, '\\end{tabular}')
    table.insert(lines, '\\end{adjustbox}}')
    table.insert(lines, '\\end{center}')
    return pandoc.RawBlock('latex', table.concat(lines, '\n'))
  end

  -- 情况 B & C：多行对照表 / 速查表（内容加权列宽，7+ 列自动横置）
  local use_landscape = (ncols >= 7 and nrows >= 3)
  local weights = {}
  local w_total = 0
  for j = 1, ncols do
    local avg = (col_cnt[j] > 0) and (col_sum[j] / col_cnt[j]) or 4.0
    local raw = use_landscape and (0.82 * col_max[j] + 0.18 * avg) or (0.65 * col_max[j] + 0.35 * avg)
    local w = math.max(raw ^ (use_landscape and 0.90 or 0.84), 3.2)
    weights[j] = w
    w_total = w_total + w
  end

  local min_share = use_landscape and 0.064 or math.min(0.11, 0.7 / ncols)
  local max_share = use_landscape and 0.27 or 0.48
  local shares = {}
  local s_total = 0
  for j = 1, ncols do
    local sh = weights[j] / w_total
    if sh < min_share then sh = min_share end
    if sh > max_share then sh = max_share end
    shares[j] = sh
    s_total = s_total + sh
  end
  for j = 1, ncols do
    shares[j] = shares[j] / s_total
  end

  local tabcolsep = '5pt'
  local fontsize = use_landscape and '\\footnotesize' or ((ncols >= 4) and '\\small' or '\\normalsize')
  local colspec_parts = { '@{}' }
  for j = 1, ncols do
    local ac = align_cmd(tbl.colspecs[j][1])
    local frac = string.format('%.4f', shares[j])
    table.insert(
      colspec_parts,
      string.format('>{%s}p{\\dimexpr %s\\linewidth - 2\\tabcolsep\\relax}', ac, frac)
    )
  end
  table.insert(colspec_parts, '@{}')
  local colspec = table.concat(colspec_parts, '')

  local lines = {}
  if use_landscape then
    table.insert(lines, '\\begin{landscape}')
  end
  table.insert(lines, '{' .. fontsize)
  table.insert(lines, '\\setlength{\\tabcolsep}{' .. tabcolsep .. '}')
  table.insert(lines, '\\setlength{\\aboverulesep}{0pt}\\setlength{\\belowrulesep}{0pt}')
  table.insert(lines, '\\setlength{\\extrarowheight}{3.5pt}')
  table.insert(lines, '\\renewcommand{\\arraystretch}{1.52}')
  table.insert(lines, '\\begin{longtable}{' .. colspec .. '}')
  table.insert(lines, '\\toprule')
  for _, h in ipairs(head_tex) do
    table.insert(lines, '\\rowcolor{tablehead} ' .. h)
  end
  if #head_tex > 0 then
    table.insert(lines, '\\midrule')
  end
  table.insert(lines, '\\endfirsthead')
  table.insert(lines, '\\toprule')
  for _, h in ipairs(head_tex) do
    table.insert(lines, '\\rowcolor{tablehead} ' .. h)
  end
  if #head_tex > 0 then
    table.insert(lines, '\\midrule')
  end
  table.insert(lines, '\\endhead')
  table.insert(lines, '\\bottomrule')
  table.insert(lines, '\\endfoot')
  table.insert(lines, '\\bottomrule')
  table.insert(lines, '\\endlastfoot')

  for idx, b in ipairs(body_tex) do
    if idx % 2 == 0 then
      table.insert(lines, '\\rowcolor{tablerowalt} ' .. b)
    else
      table.insert(lines, b)
    end
  end

  table.insert(lines, '\\end{longtable}')
  table.insert(lines, '}')
  if use_landscape then
    table.insert(lines, '\\end{landscape}')
  end

  return pandoc.RawBlock('latex', table.concat(lines, '\n'))
end

-- ---- 5. 代码块 -> codebox + Verbatim ----

local function handle_codeblock(el)
  local tex = table.concat({
    '\\begin{codebox}',
    '\\begin{Verbatim}[fontsize=\\footnotesize]',
    el.text,
    '\\end{Verbatim}',
    '\\end{codebox}'
  }, '\n')
  return pandoc.RawBlock('latex', tex)
end

-- ---- 6. 高亮 [待核实 @MM:SS：...] ----

local function handle_inlines(inlines)
  local txt = utils.stringify(inlines)
  if not txt:find('[待核实', 1, true) then
    return nil
  end
  local out = {}
  local i = 1
  while i <= #inlines do
    local tok = inlines[i]
    if tok.t == 'Str' and tok.text:find('%[待核实') then
      local buf = { tok }
      local found_close = tok.text:find('%]') ~= nil
      while not found_close and i < #inlines do
        i = i + 1
        table.insert(buf, inlines[i])
        if inlines[i].t == 'Str' and inlines[i].text:find('%]') then
          found_close = true
        end
      end
      local full = utils.stringify(buf)
      local pre, tag, post = full:match('^(.-)(%[待核实.-%])(.*)$')
      if tag then
        if pre ~= '' then table.insert(out, pandoc.Str(pre)) end
        table.insert(out, pandoc.RawInline('latex', '\\pendingnote{' .. latex_escape(tag) .. '}'))
        if post ~= '' then table.insert(out, pandoc.Str(post)) end
      else
        for _, b in ipairs(buf) do table.insert(out, b) end
      end
    else
      table.insert(out, tok)
    end
    i = i + 1
  end
  return out
end

-- ---- 7. 清理紧接标题前的 ---，处理横版宽表同页及防孤立标题 ----

local function handle_blocks(blocks)
  local out = {}
  local i = 1
  local n = #blocks
  while i <= n do
    local blk = blocks[i]
    if blk.t == 'HorizontalRule' then
      local nxt = blocks[i + 1]
      if not (nxt and nxt.t == 'Header') then
        table.insert(out, pandoc.RawBlock('latex', '\\softdivider'))
      end
      i = i + 1
    elseif blk.t == 'Header'
       and i + 1 <= n
       and blocks[i + 1].t == 'RawBlock'
       and blocks[i + 1].format == 'latex'
       and blocks[i + 1].text:sub(1, 17) == '\\begin{landscape}'
    then
      local rest = blocks[i + 1].text:sub(18)
      table.insert(out, pandoc.RawBlock('latex', '\\begin{landscape}'))
      table.insert(out, blk)
      table.insert(out, pandoc.RawBlock('latex', rest))
      i = i + 2
    elseif blk.t == 'Header' then
      local nxt = blocks[i + 1]
      local nxt2 = blocks[i + 2]
      local next_is_header = (nxt and nxt.t == 'Header')
      local next_is_longtable = (
        nxt and nxt.t == 'RawBlock' and nxt.format == 'latex'
        and nxt.text:find('\\begin{longtable}', 1, true) ~= nil
      )
      local next2_is_longtable = (
        next_is_header and nxt2 and nxt2.t == 'RawBlock' and nxt2.format == 'latex'
        and nxt2.text:find('\\begin{longtable}', 1, true) ~= nil
      )
      if (next_is_longtable or next2_is_longtable) and blk.level <= 2 then
        table.insert(out, pandoc.RawBlock('latex', '\\clearpage'))
      elseif not next_is_longtable then
        local need = nil
        if blk.level == 1 then
          need = next_is_header and '10\\baselineskip' or '7\\baselineskip'
        elseif blk.level == 2 then
          need = next_is_header and '9\\baselineskip' or '6\\baselineskip'
        elseif blk.level == 3 then
          need = next_is_header and '7\\baselineskip' or '5\\baselineskip'
        elseif blk.level == 4 then
          need = '4\\baselineskip'
        end
        if need then
          table.insert(out, pandoc.RawBlock('latex', '\\needspace{' .. need .. '}'))
        end
      end
      table.insert(out, blk)
      i = i + 1
    else
      table.insert(out, blk)
      i = i + 1
    end
  end
  return out
end

-- 显式两阶段顺序：确保 Meta() 在所有块与行内过滤器之前完成配置加载
return {
  { Meta = handle_meta },
  {
    BlockQuote = handle_blockquote,
    Figure = handle_figure,
    Para = handle_para,
    Table = handle_table,
    CodeBlock = handle_codeblock,
    Inlines = handle_inlines,
    Blocks = handle_blocks,
  },
}
