"""README의 구조도 2장을 만든다: python docs/architecture/make_diagrams.py (저장소 루트에서)"""
FONT="'Malgun Gothic','Apple SD Gothic Neo','Noto Sans KR',sans-serif"
C={'blue':('#EAF2FB','#2E73B8'),'green':('#EAF6EC','#2E8B57'),'orange':('#FFF3E0','#C77700'),'purple':('#F2ECFB','#7B4FC9'),'gray':('#F5F5F5','#777777'),'white':('#FFFFFF','#777777')}
class S:
    def __init__(s,w,h,title,desc):
        s.o=[f'<svg xmlns="http://www.w3.org/2000/svg" viewBox="0 0 {w} {h}" font-family="{FONT}" role="img" aria-labelledby="t d">',
        f'<title id="t">{title}</title><desc id="d">{desc}</desc>',
        '<defs><marker id="a" viewBox="0 0 10 10" refX="9" refY="5" markerWidth="7" markerHeight="7" orient="auto"><path d="M0,0 L10,5 L0,10 z" fill="#444"/></marker></defs>',
        f'<rect width="{w}" height="{h}" fill="#fff"/>']
    def text(s,x,y,t,size=14,b=False,anchor='middle',fill='#222'):
        w=' font-weight="bold"' if b else ''
        s.o.append(f'<text x="{x}" y="{y}" font-size="{size}" text-anchor="{anchor}" fill="{fill}"{w}>{t}</text>')
    def box(s,x,y,w,h,c,head,lines=()):
        f,k=C[c]; s.o.append(f'<rect x="{x}" y="{y}" width="{w}" height="{h}" rx="8" fill="{f}" stroke="{k}" stroke-width="1.5"/>')
        y0=y+h/2-(len(lines)*18)/2+5
        s.text(x+w/2,y0,head,15,True)
        for i,l in enumerate(lines): s.text(x+w/2,y0+19+18*i,l,13,fill='#444')
    def area(s,x,y,w,h,label,k='#2E73B8',f='#FAFCFF',dash=False):
        d=' stroke-dasharray="6 4"' if dash else ''
        s.o.append(f'<rect x="{x}" y="{y}" width="{w}" height="{h}" rx="12" fill="{f}" stroke="{k}" stroke-width="1.5"{d}/>')
        s.text(x+16,y+24,label,14,True,'start',k)
    def arrow(s,d,label=None,lx=0,ly=0,anchor='middle'):
        s.o.append(f'<path d="{d}" fill="none" stroke="#444" stroke-width="1.6" marker-end="url(#a)"/>')
        if label: s.text(lx,ly,label,12.5,False,anchor,'#444')
    def save(s,p): open(p,'w',encoding='utf-8',newline='\n').write('\n'.join(s.o+['</svg>\n']))

s=S(1200,690,'LLM 서빙 플랫폼 구조','사용자 요청은 ALB와 라우터를 거쳐 모델별 vLLM 파드로 간다. KEDA와 Karpenter가 파드와 GPU 노드를 늘리고, Argo CD가 Git의 release 브랜치대로 배포한다.')
s.area(240,20,940,510,'AWS VPC · EKS 클러스터 (us-east-1)')
s.box(20,85,180,80,'white','사용자',['OpenAI 호환 API'])
s.box(20,235,180,90,'gray','ECR · S3',['컨테이너 이미지 · gpt2-xl 모델','파드가 시작할 때 사용'])
s.box(270,85,140,80,'blue','ALB',['외부 진입점'])
s.box(480,70,230,110,'blue','라우터 (FastAPI)',['API 키 · 요청량 제한 (429)','가장 한가한 파드로 전달','새 버전은 일부만 (카나리)'])
s.area(800,60,355,250,'GPU 노드 (필요할 때만 생성)','#2E8B57','#F8FCF9',True)
s.box(820,98,315,56,'green','vLLM: tinystories-gpt2-30m-sft',['g4dn.xlarge (T4)'])
s.box(820,166,315,56,'green','vLLM: gpt2-xl',['g5.xlarge (A10G)'])
s.box(820,234,315,56,'green','vLLM: 온보딩으로 추가된 모델',['측정으로 고른 GPU'])
s.box(480,245,230,70,'orange','Prometheus',['지연 · 대기 요청 · GPU · 비용'])
s.box(270,245,140,70,'orange','Grafana · Slack',['대시보드 · 알림'])
s.box(480,370,230,60,'orange','KEDA',['요청 수에 맞춰 파드 수 결정'])
s.box(820,370,315,60,'orange','Karpenter',['파드가 들어갈 GPU 노드 생성 · 삭제'])
s.box(270,460,885,50,'purple','Argo CD',['release 브랜치대로 라우터와 모델을 배포하고, 손으로 바꾼 것은 되돌림'])
s.arrow('M200,125 H268'); s.arrow('M410,125 H478'); s.arrow('M710,125 H798','요청',754,116)
s.arrow('M800,280 H712','지표',756,271); s.arrow('M480,280 H412'); s.arrow('M595,315 V368')
s.arrow('M710,400 H818','자리 없는 파드',764,391); s.arrow('M977,370 V312','노드',987,346,'start')
s.area(20,555,1160,115,'GitHub','#7B4FC9','#FCFAFF')
for x,h,l in((110,'Pull Request',['사람이 승인']),(400,'main',['승인된 변경']),(690,'CI (GitHub Actions)',['테스트 · 이미지 빌드 · 취약점 검사'])): s.box(x,590,240 if x>600 else 180,60,'white',h,l)
s.box(1000,590,155,60,'purple','release',['CI 통과한 것만'])
s.arrow('M290,620 H398'); s.arrow('M580,620 H688'); s.arrow('M930,620 H998'); s.arrow('M1077,590 V512','60초마다 확인',1087,548,'start')
s.save('docs/architecture/overview.svg')

s=S(1200,330,'모델 온보딩 흐름','요청 파일을 넣으면 후보 GPU를 거르고, 임시 GPU에서 부하 테스트를 한 뒤, 가장 싼 조합을 배포 제안으로 만든다. 사람은 두 번 승인한다.')
s.area(225,20,620,215,'자동: Argo Workflows','#C77700','#FFFDF8')
s.box(15,80,170,100,'white','요청 파일',['모델 ID','SLO · 예상 트래픽'])
s.box(245,80,170,100,'orange','① 후보 거르기',['메모리 · 대역폭 계산','CloudGPUFit 예측'])
s.box(450,80,170,100,'orange','② 부하 테스트',['후보마다 임시 GPU','동시 요청 1 → 128'])
s.box(655,80,170,100,'orange','③ 결정',['SLO를 지키는','가장 싼 종류와 대수'])
s.box(885,80,135,100,'purple','④ 배포 PR',['근거 보고서 포함','사람이 승인'])
s.box(1050,80,135,100,'purple','⑤ 공개 PR',['라우터에 등록','사람이 승인'])
for a,b in((185,243),(415,448),(620,653),(825,883),(1020,1048)): s.arrow(f'M{a},130 H{b}')
s.arrow('M740,180 V210 H535 V182','뺀 후보 중 더 쌀 수 있는 것만 추가로 측정',637,228)
s.text(15,275,'측정이 끝난 임시 GPU는 자동으로 삭제된다.',13.5,anchor='start',fill='#444')
s.text(15,300,'④가 승인되면 Argo CD가 모델을 배포하고, 모델이 준비된 뒤 ⑤로 공개한다.',13.5,anchor='start',fill='#444')
s.save('docs/architecture/onboarding.svg')
