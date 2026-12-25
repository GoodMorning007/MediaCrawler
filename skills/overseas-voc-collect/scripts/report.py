"""Offline, repeatable workbook and summary export for a completed collection."""
import json
from pathlib import Path


def rows(path):
    return [json.loads(line) for line in Path(path).read_text(encoding="utf-8-sig").splitlines() if line.strip()]


def build_report(directory):
    from openpyxl import Workbook
    from openpyxl.styles import Font, PatternFill, Alignment
    directory=Path(directory)
    manifest=json.loads((directory/'manifest.json').read_text(encoding='utf-8'))
    items=rows(directory/'items.jsonl')
    tasks=[{'platform':platform,**state} for platform,state in manifest['sources'].items()]
    with (directory/'tasks.jsonl').open('w',encoding='utf-8') as f:
        for task in tasks:f.write(json.dumps(task,ensure_ascii=False)+'\n')
    summary={'run_id':manifest['run_id'],'status':manifest['status'],'counts':manifest['coverage'], 'by_platform':{}}
    for platform,state in manifest['sources'].items():
        subset=[x for x in items if x['platform']==platform]
        summary['by_platform'][platform]={
            'status':state['status'],'posts':sum(x['unit_type']=='note' for x in subset),
            'comments':sum(x['unit_type']=='comment' for x in subset),'replies':sum(x['unit_type']=='reply' for x in subset),
            'known_content_items':len({x['content_id'] for x in subset}),
            'warnings':state.get('warnings',[]),'error':state.get('error')}
    (directory/'summary.json').write_text(json.dumps(summary,ensure_ascii=False,indent=2)+'\n',encoding='utf-8')
    workbook=Workbook();workbook.remove(workbook.active)

    def sheet(name,headers,data,widths):
        ws=workbook.create_sheet(name)
        for row in [headers,*data]:
            ws.append([json.dumps(x,ensure_ascii=False) if isinstance(x,(list,dict)) else x for x in row])
        for row in ws:
            for cell in row:
                if isinstance(cell.value,str):
                    # Preserve platform IDs and make external text inert in Excel.
                    cell.value=cell.value[:32720]+('…全文见 items.jsonl' if len(cell.value)>32720 else '')
                    cell.data_type='s'
                cell.alignment=Alignment(vertical='top',wrap_text=True)
        for cell in ws[1]:cell.font=Font(bold=True,color='FFFFFF');cell.fill=PatternFill('solid',fgColor='1F4E78')
        ws.freeze_panes='A2';ws.auto_filter.ref=ws.dimensions
        for col,width in widths.items():ws.column_dimensions[col].width=width
        return ws
    sheet('采集概览',['平台','状态','已采主帖','一级评论','回复','涉及主题或作品','警告','错误'],
          [[p,s['status'],s['posts'],s['comments'],s['replies'],s['known_content_items'],s['warnings'],s['error']] for p,s in summary['by_platform'].items()],
          {'A':18,'B':20,'C':14,'D':14,'E':14,'F':20,'G':60,'H':45})
    overview=workbook['采集概览'];overview.append([]);overview.append(['说明','数量为本轮已导出的窗口内记录。YouTube 仅采评论，未采视频正文；涉及作品数不等于已获取主帖正文数。'])
    overview.append(['采集层级','任务记录按平台批次保存，不代表每一个 HTTP 请求。原始响应保存在 raw/。未单独获取作者主页。'])
    fields=['platform','content_id','unit_id','unit_type','title','text','published_at','collected_at','url','parent_unit_id','author_id','raw_ref']
    headers=['平台','作品或主题ID','来源单元ID','类型','主帖标题','原文','发布时间','采集时间','原始链接','父单元ID','公开作者标识','原文定位']
    for name,subset in [('主帖',[x for x in items if x['unit_type']=='note']),('评论与回复',[x for x in items if x['unit_type']!='note'])]:
        sheet(name,headers,[[x.get(k) for k in fields] for x in subset],{'A':18,'B':24,'C':26,'D':14,'E':36,'F':80,'G':27,'H':27,'I':48,'J':26,'K':25,'L':55})
    sheet('任务记录',['平台','状态','捕获记录','导出记录','配置与上限','试采上限','警告','错误'],
          [[x['platform'],x['status'],x['captured_units'],x.get('exported_units'),x.get('configured_limits'),x.get('pilot_limit'),x.get('warnings'),x.get('error')] for x in tasks],
          {'A':18,'B':22,'C':14,'D':14,'E':75,'F':14,'G':75,'H':50})
    destination=directory/'采集结果.xlsx';workbook.save(destination)
    return {'status':manifest['status'],'run_dir':str(directory.resolve()),'workbook':str(destination.resolve()),'summary':summary}
