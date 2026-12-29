import os,re,json,time,html,shutil,hashlib,smtplib,tempfile,unicodedata,datetime as dt
from pathlib import Path
from email.message import EmailMessage
import requests
from pypdf import PdfReader

CFG=json.load(open('config.json',encoding='utf-8'))
AGORA=dt.datetime.now(dt.timezone.utc)-dt.timedelta(hours=3)
HOJE=str(AGORA.date())
MESES='janeiro fevereiro marco abril maio junho julho agosto setembro outubro novembro dezembro'.split()
H={'User-Agent':'RadarLicitacoes/1.0'}
ia_usos=0

def norm(t): return unicodedata.normalize('NFD',t).encode('ascii','ignore').decode().lower()
def baixar(url,**k):
    r=requests.get(url,headers=H,timeout=300,**k); r.raise_for_status(); return r
def achar(p,t,padrao=''):
    m=re.search(p,t,re.I); return ' '.join(m.group(1).split()) if m else padrao

def prazo(t):
    n=norm(t)
    for m in re.finditer(r'(abertura|sessao|propostas|disputa|recebimento|ate o dia)(.{0,120}?)(\d{1,2})(?:/(\d{1,2})/| de ([a-z]+) de )(\d{4})',n,re.S):
        try:
            mes=int(m[4]) if m[4] else MESES.index(m[5])+1
            return str(dt.date(int(m[6]),mes,int(m[3])))
        except ValueError: pass
    return ''

def gemini(texto):
    global ia_usos
    chave=os.getenv('GEMINI_API_KEY')
    if not chave or ia_usos>=CFG['limite_ia']: return None
    ia_usos+=1; time.sleep(6)
    pedido='Extraia do texto, sem inventar, um JSON com as chaves municipio, orgao, processo, objeto, prazo (AAAA-MM-DD ou vazio), valor, contato.\n\n'+texto[:12000]
    try:
        r=requests.post('https://generativelanguage.googleapis.com/v1beta/models/gemini-flash-latest:generateContent',headers={'x-goog-api-key':chave},timeout=120,
            json={'contents':[{'parts':[{'text':pedido}]}],'generationConfig':{'responseMimeType':'application/json'}})
        r.raise_for_status()
        j=json.loads(r.json()['candidates'][0]['content']['parts'][0]['text'])
        return j if isinstance(j,dict) else None
    except Exception as e:
        print('IA indisponível:',e); return None

def analisar(texto,uf,link,pagina,d):
    n=norm(texto); titulo=n[:500]
    cat = next((c for c, ks in CFG['categorias'].items() if any(k in n for k in ks)), None)
    proc=achar(r'(?:preg[aã]o|processo|dispensa|concorr[eê]ncia)[^\d\n]{0,40}(\d[\d./-]*/\d{2,4})',texto)
    mun=achar(r'(?:PREFEITURA MUNICIPAL|MUNIC[IÍ]PIO) DE ([A-ZÀ-Ú\' ]{3,40})',texto,'Não identificado').title()
    fim=next((k for k in CFG['ignorar'] if k in titulo),None)
    if fim:
        for a in d['avisos']:
            if proc and a['uf']==uf and a['p']==proc and a['m']==mun:
                a['status']='Encerrado/alterado: '+fim; a['atualizacao']=link
        return
    if not cat or not any(k in n for k in CFG['licitacao']): return
    obj=achar(r'objeto\s*:?\s*(.{20,400}?)(?:\.\s|\n\s*\n|$)',texto.replace('-\n',''),' '.join(texto.split())[:300])
    if any(w in n for w in ('impress', 'grafic', 'escolar', 'caderno', 'cartilha', 'apostila', 'prova', 'gabarito')): return
    k=hashlib.sha1(f'{uf}|{mun}|{proc}|{norm(obj)[:100]}'.encode()).hexdigest()[:16]
    if any(a['k']==k for a in d['avisos']): return
    a=dict(k=k,uf=uf,c=cat,m=mun,u=achar(r'(secretaria [^\n,.;]{3,60}|fundo municipal [^\n,.;]{3,40})',texto),p=proc,o=obj,d=prazo(texto),
        v=achar(r'(R\$\s*[\d.,]+)','texto','Não informado no aviso'),t=achar(r'([\w.+-]+@[\w-]+\.[\w.]+)',texto,'Não informado no aviso'),
        x=' '.join(texto.split())[:600],pub=HOJE,fonte=link,pagina=pagina,status='Aberto',status_conferencia='Regra',motivo='')
    ia=gemini(texto)
    if ia:
        a['status_conferencia']='Conferido'
        di=str(ia.get('prazo') or '')
        if a['d'] and di and a['d']!=di:
            a['status_conferencia']='Inconclusivo'; a['motivo']=f"Prazo divergente: regra {a['d']}, IA {di}"
        elif not a['d'] and re.fullmatch(r'\d{4}-\d\d-\d\d',di):
            a['d']=di; a['status_conferencia']='Inconclusivo'; a['motivo']='Prazo lido só pela IA'
        for campo,nome in (('u','orgao'),('t','contato'),('v','valor')):
            if ia.get(nome) and (not a[campo] or a[campo].startswith('Não')): a[campo]=str(ia[nome])
    if not a['d'] and not a['motivo']: a['motivo']='Sem data: Conferir'
    if a['d'] and a['d']<HOJE: return
    d['avisos'].append(a)

def ler_pdf(caminho,uf,link,d):
    paginas=[]
    for i,p in enumerate(PdfReader(caminho).pages,1):
        try: t=p.extract_text() or ''
        except Exception: t=''
        if len(t.strip())<30: d['paginas_ignoradas'].append({'arquivo':link,'pagina':i,'data':HOJE})
        else: paginas.append(f'\f{i}\f{t}')
    if not paginas: raise ValueError('nenhuma página com texto')
    pagina=1
    for bloco in re.split(r'C[oó]digo Identificador:\s*\w+',''.join(paginas)):
        marcas=re.findall(r'\f(\d+)\f',bloco)
        limpo=re.sub(r'\f\d+\f','\n',bloco)
        analisar(limpo,uf,link,pagina,d)
        if marcas: pagina=int(marcas[-1])

def sigpub(f,d):
    pagina=html.unescape(baixar(f['url']).text)
    links=list(dict.fromkeys(re.findall(r'https://www-storage\.voxtecnologia\.com\.br/\?[^"\' <>]+?\.pdf(?!\.jpg)',pagina)))[:3]
    if not links: raise ValueError('link do PDF não encontrado')
    for link in links:
        if link in d['lidos']: continue
        conteudo=baixar(link).content
        if not conteudo.startswith(b'%PDF'): raise ValueError('o portal não entregou um PDF')
        with tempfile.NamedTemporaryFile(suffix='.pdf') as t:
            t.write(conteudo); t.flush(); ler_pdf(t.name,f['uf'],link,d)
        d['lidos'].append(link)

def dou(f,d):
    r=baixar(f['url'],params={'secao':'do3','data':AGORA.strftime('%d-%m-%Y')})
    m=re.search(r'<script id="params" type="application/json">(.*?)</script>',r.text,re.S)
    if not m: raise ValueError('lista do DOU não encontrada')
    chaves=[k for ks in CFG['categorias'].values() for k in ks]
    for item in json.loads(m[1]).get('jsonArray',[]):
        if not any(k in norm(item.get('title','')+' '+item.get('content','')) for k in chaves): continue
        link='https://www.in.gov.br/web/dou/-/'+item['urlTitle']
        if link in d['lidos']: continue
        texto=html.unescape(re.sub(r'<[^>]+>',' ',baixar(link).text.split('texto-dou',1)[-1]))[:20000]
        for uf,p in (('AL',r'Alagoas|/AL\b'),('RN',r'Rio Grande do Norte|/RN\b')):
            if re.search(p,texto): analisar(texto,uf,link,'DOU',d)
        d['lidos'].append(link)

def pastas(nome):
    achadas=sorted(p for p in Path('.').iterdir() if p.is_dir() and p.name.lower()==nome)
    return sorted(achadas,key=lambda p:p.name!=nome) or [Path(nome)]

def manuais(d):
    saida=pastas('processados')[0]
    for arq in [a for p in pastas('entradas_manuais') for a in p.glob('*')]:
        if arq.suffix.lower()!='.pdf': continue
        uf='RN' if arq.name.upper().startswith('RN') else 'AL'
        destino=saida/f'{HOJE}_{arq.name}'
        try:
            ler_pdf(arq,uf,str(destino),d); saida.mkdir(exist_ok=True); shutil.move(arq,destino); d['fontes'][arq.name]='OK (manual)'
        except Exception as e: d['fontes'][arq.name]=f'FALHA: {e}'

def email(d):
    user,senha=os.getenv('GMAIL_USER'),os.getenv('GMAIL_APP_PASSWORD')
    if not (user and senha): raise SystemExit('Faltam GMAIL_USER e GMAIL_APP_PASSWORD')
    ab=sorted([a for a in d['avisos'] if a['status']=='Aberto' and (not a['d'] or a['d']>=HOJE)],key=lambda a:a['d'] or '9999')
    linhas=[f"{a['uf']} | {a['m']} | {a['c']}\n{a['o']}\nPrazo: {a['d'] or 'CONFERIR'} | {a['v']} | {a['status_conferencia']} {a['motivo']}\n{a['fonte']} (pág. {a['pagina']})" for a in ab]
    ig=[f"{p['arquivo']} pág. {p['pagina']}" for p in d['paginas_ignoradas'] if p['data']==HOJE]
    m=EmailMessage(); m['Subject']=f'Radar de Licitações AL e RN - {HOJE}'; m['From']=user; m['To']=', '.join(CFG['destinatarios'])
    m.set_content('STATUS DAS FONTES\n'+'\n'.join(f'{k}: {v}' for k,v in d['fontes'].items())+f'\n\nABERTOS ({len(ab)})\n\n'+('\n\n'.join(linhas) or 'Sem oportunidades.')+f'\n\nPÁGINAS IGNORADAS HOJE ({len(ig)})\n'+'\n'.join(ig[:100]))
    with smtplib.SMTP_SSL('smtp.gmail.com',465) as s: s.login(user,senha); s.send_message(m)

def main():
    d=json.load(open('dados.json',encoding='utf-8'))
    d['fontes']={}
    d['paginas_ignoradas']=d['paginas_ignoradas'][-300:]
    for f in CFG['fontes']:
        try:
            {'sigpub':sigpub,'dou':dou}[f['tipo']](f,d); d['fontes'][f['url']]='OK'
        except Exception as e: d['fontes'][f['url']]=f'FALHA: {e}'
    manuais(d)
    d['lidos']=d['lidos'][-500:]; d['atualizado']=AGORA.strftime('%d/%m/%Y %H:%M')
    json.dump(d,open('dados.json','w',encoding='utf-8'),ensure_ascii=False,indent=1)
    print(json.dumps(d['fontes'],ensure_ascii=False,indent=1))
    email(d)

if __name__=='__main__': main()
