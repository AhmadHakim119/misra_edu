"""Explicit instructor allocations constrain replacement rubric proposals."""
import html
import re
from decimal import Decimal

NUMBER=r'\d+(?:\.\d+)?'
MARKING=re.compile(r'\b(?:marking|rubric)\s*\(\s*('+NUMBER+r')\s*(?:pts?|points?|marks?)\s*\)\s*:[ \t]*',re.I)
QUESTION_TOTAL=re.compile(r'\bQuestion\s+[\w.]+\s*:?[^\n]*?\(\s*('+NUMBER+r')\s*(?:pts?|points?|marks?)\b',re.I)


def _allocations(text,maximum):
    repeated=re.search(r'^\s*('+NUMBER+r')\s+per\s+([^()]+?)\s*\(([^)]+)\)',text,re.I)
    if repeated:
        unit=Decimal(repeated.group(1));noun=repeated.group(2).strip()
        children=re.findall(r'(?:^|\+\s*)('+NUMBER+r')\s+([^+]+)',repeated.group(3))
        if unit<=0 or maximum%unit or not children or sum(Decimal(points) for points,_ in children)!=unit:
            raise ValueError('The per-item allocations must add up to each item’s marks and divide the part total exactly.')
        count=int(maximum/unit)
        if not 1<=count<=24:raise ValueError('Use at most 24 repeated scoring items.')
        return [{'title':f'{noun} {index} {title.strip().rstrip(".")}', 'points':float(Decimal(points))} for index in range(1,count+1) for points,title in children]
    per_item=re.match(r'^\s*('+NUMBER+r')\s+per\s+([\w-]+)\b',text,re.I)
    if per_item:
        unit=Decimal(per_item.group(1))
        if unit<=0 or maximum%unit or not 1<=maximum/unit<=24:
            raise ValueError('The per-item marks must divide the part total exactly.')
        return [{'title':f'{per_item.group(2)} {index}', 'points':float(unit)} for index in range(1,int(maximum/unit)+1)]
    # Split only at allocation boundaries, preserving commas and line wrapping
    # inside a criterion (including parenthetical explanations).
    chunks=re.split(r'[,;]\s*(?='+NUMBER+r'\s+)',text.strip())
    rows=[]
    for chunk in chunks:
        match=re.fullmatch(r'\s*('+NUMBER+r')\s+(.+?)\s*',chunk,re.S)
        if not match:
            return None
        rows.append((match.group(1),' '.join(match.group(2).split())))
    if not rows:return None
    if sum(Decimal(points) for points,_ in rows)!=maximum:
        raise ValueError('The allocations in your instructions do not add up to their stated marking total. Correct the instruction before generating.')
    return [{'title':title.strip().rstrip('.'), 'points':float(Decimal(points))} for points,title in rows]


def repair_contract(instructions):
    if not instructions:return None
    instructions=html.unescape(instructions).replace('**','').replace('\\\n','\n')
    matches=list(MARKING.finditer(instructions))
    if not matches:return None
    allocations=[];parts=[];maximum=Decimal(0)
    for index,match in enumerate(matches,1):
        part_maximum=Decimal(match.group(1))
        if not 0<part_maximum<=Decimal('9999.99') or part_maximum*100!=(part_maximum*100).to_integral_value():raise ValueError('The requested total needs positive marks with up to two decimals.')
        body=instructions[match.end():matches[index].start() if index<len(matches) else len(instructions)]
        body=re.split(r'\n\s*(?:\([A-Za-z]\)\s+|Model Answer\s*:|CLO\d)',body,maxsplit=1,flags=re.I)[0]
        body=re.sub(r'\s*(?:\([A-Za-z]\)|Question\s+[\w.]+\s*:)\s*$', '', body,flags=re.I).strip()
        rows=_allocations(body,part_maximum)
        if rows is None:return None
        allocations.extend(rows);maximum+=part_maximum
        parts.append({'part':index,'max_score':float(part_maximum),'criteria':rows})
    # A label such as 'Question 1: Marking (2 pts)' names a section;
    # its allocation is not an independent whole-question heading.
    header=next((match for match in QUESTION_TOTAL.finditer(instructions)
        if not re.search(r'\b(?:marking|rubric)\s*\(',match.group(0),re.I)),None)
    if header and Decimal(header.group(1))!=maximum:
        raise ValueError(f'The marking sections total {maximum:g} marks, but the question heading states {Decimal(header.group(1)):g}. Include all parts or clarify the intended scope before generating.')
    if maximum>Decimal('9999.99'):raise ValueError('The combined question total cannot exceed 9999.99 marks.')
    if len(allocations)>24 or any(not a['title'] or len(a['title'])>160 or a['points']<=0 or Decimal(str(a['points']))*100!=(Decimal(str(a['points']))*100).to_integral_value() for a in allocations):raise ValueError('Use at most 24 named, positive mark allocations with up to two decimals.')
    return {'max_score':float(maximum),'criteria':allocations,'parts':parts}


def validate_repair_allocations(rubric,contract):
    if not contract:return
    normal=lambda value:re.sub(r'\W+','',value.casefold())
    if len(rubric.criteria)!=len(contract['criteria']):raise ValueError('Use exactly the requested criterion groups; do not add old criteria or split the allocations.')
    for actual,expected in zip(rubric.criteria,contract['criteria']):
        if Decimal(str(actual.points))!=Decimal(str(expected['points'])) or normal(actual.title)!=normal(expected['title']):
            raise ValueError('Keep the requested category titles, order and exact mark allocations: '+', '.join(f"{row['title']} = {row['points']:g}" for row in contract['criteria']))
