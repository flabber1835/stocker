// Presentation only. The caller owns session verification and never supplies a forecast.
export function reelPlan(cents, reduced = false, nextDigit = () => Math.floor(Math.random() * 10)) {
  if (!Number.isSafeInteger(cents) || Math.abs(cents) >= 999950) return null
  const amount = Math.floor((Math.abs(cents) + 50) / 100) * Math.sign(cents) || 0
  const digits = String(Math.abs(amount))
  let faces = digits
  while (!reduced && faces.length < 4) {
    const extra = nextDigit()
    if (!Number.isInteger(extra) || extra < 0 || extra > 9) return null
    faces += String(extra)
  }
  const steps = []
  for (let n = faces.length; n > digits.length; n--) steps.push(faces.slice(0, n - 1))
  return {
    amount, faces, steps,
    stops: [1.39, 1.93, 2.47, 3.01, 3.71 + steps.length * replayInterval]
  }
}

const {sin, cos, exp} = Math, T = Math.PI * 2
const replayInterval = .8
const restartAt = index => 3.31 + index * replayInterval
const replaySpan = .65
function random(seed) {
  return () => {
    seed = (Math.imul(1664525, seed) + 1013904223) >>> 0
    return seed / 4294967296
  }
}

// A single audio buffer keeps the ratchets, individual stops and final cue on one clock.
export function effects(context,stops,result){
  const rate=context.sampleRate
  const last=stops[4]
  const clip=context.createBuffer(1,Math.ceil((last+1.36)*rate),rate)
  const wave=clip.getChannelData(0)
  const noise=random(523)
  const tap=(start,length,fn)=>{
    const anchor=Math.round(start*rate)
    const n=Math.min(Math.floor(length*rate),wave.length-anchor)
    for(let i=0;i<n;i++)wave[anchor+i]+=fn(i/rate,i)
  }
  // Keep the original four-digit spin identical, even for a longer reveal.
  const spinEnd=3.71
  let low=0,band=0
  for(let turn=0;turn<5;turn++){
    const end=turn===0?spinEnd:stops[4-turn]
    const rateOfTurn=15.5+turn*.92
    let when=.012+turn*.011
    while(when<end-.07){
      const speed=Math.min(1,(end-when)*4+.16)
      const pitch=1250+202*turn+noise()*100
      const level=(.016+noise()*.023)*speed
      tap(when,.037,t=>level*(sin(T*pitch*t)*exp(-t*191)+(noise()-.5)*1.3*exp(-t*139)+.6*sin(T*260*t)*exp(-t*90)))
      when+=(1+.055*noise())/(speed*rateOfTurn)
    }
  }
  tap(.004,spinEnd,t=>{
    const count=(t<stops[0])+(t<stops[1])+(t<stops[2])+(t<stops[3])+(t<spinEnd)
    const gain=Math.sqrt(count/5)*Math.min(1,t*12,(spinEnd-t)*24)
    low+=.113*(noise()*2-1-low)
    band+=.027*(low-band)
    return gain*(.17*(low-band)+.026*sin(T*(101*t+.08*sin(t*28)))+.008*sin(T*203*t))
  })
  for(const [i,sec] of stops.entries()){
    tap(sec,.15,t=>{
      const body=sin(T*(212*t+.76*(1-exp(-66*t))))*exp(-37*t)
      const edge=sin(T*(1370+i*28)*t)*exp(-100*t)
      return .238*body+.143*edge+.25*(noise()*2-1)*exp(-139*t)
    })
    tap(sec+.032,.085,t=>.091*(sin(T*580*t)+noise()-.5)*exp(-78*t))
  }
  const clicks=random(448)
  for(let i=0;i<Math.round((last-spinEnd)/replayInterval);i++){
    const at=restartAt(i)
    for(const offset of [0,.109,.175,.227,.278,.337,.407,.496]){
      tap(at+offset,.032,t=>.038*(sin(T*1510*t)+clicks()-.5)*exp(-148*t))
    }
    tap(at+replaySpan,.12,t=>.158*(sin(T*342*t)+clicks()-.5)*exp(-48*t))
  }
  if(result>=0){
    for(let n=0;n<3;n++){
      tap(last+.135+n*.212,.76,t=>{
        const bell=.18*sin(T*1180*t)*exp(-6.8*t)+.094*sin(T*2405*t)*exp(-10*t)
          +.042*sin(T*3868*t)*exp(-17*t)+.03*sin(T*5568*t)*exp(-57*t)
        return Math.min(1,850*t)*bell
      })
    }
  }else if(result<0){
    let armature=0,reed=0,grit=0
    tap(last+.145,1.105,(t,i)=>{
      const release=Math.max(0,t-.92)
      const speed=1+.03*exp(-49*t)+.0026*sin(T*12.2*t)-.056*(1-exp(-release*36))
      armature+=T*119.8*speed/rate
      reed+=T*158.6*(speed+.003*sin(T*6.5*t))/rate
      grit+=.35*(noise()*2-1-grit)
      const drive=Math.tanh(4.2*(sin(armature)+.38*sin(armature*2+.7)))
      const horn=(phase)=>.25*sin(phase)+.28*sin(3*phase)+.42*sin(4*phase+.7)
        +.31*sin(5*phase+.9)+.38*sin(7*phase)+.145*sin(9*phase+.15)+.08*sin(13*phase)
      const voltage=drive*.49+horn(armature)+.84*horn(reed)+.16*grit
      const envelope=Math.min(1,t*310)*exp(-release*35)*(.952+.048*sin(armature))
      return envelope*(.221*Math.tanh(voltage*1.65)+.049*voltage)
    })
  }
  return clip
}

function positionReel(drum,value,blankAt=Infinity){
  for(let i=0;i<10;i++){
    const char=drum.children[i]
    const distance=value-i
    const offset=distance-10*Math.round(distance/10)
    const visible=Math.abs(offset)<1.8 && Math.round(value-offset)<blankAt
    if(char.hidden===visible)char.hidden=!visible
    if(!visible)continue
    const angle=offset*T/10
    const y=153.884*sin(angle)
    const height=cos(angle)
    char.style.transform="translateY("+y.toFixed(3)+"%) scale("+(0.955+.045*height).toFixed(3)+","+height.toFixed(3)+")"
  }
}
function rollDistance(seconds,span){
  const a=.145,b=.235,tail=span-seconds
  const full=span-.5*(a+b)
  if(seconds<=a)return .5*seconds*seconds/a/full
  if(tail<=b)return 1-.5*tail*tail/b/full
  return (seconds-.5*a)/full
}

export function wireReels(within, motionPref, readSession, fresh, sound = () => true) {
  const door=within(".rx-door"),entry=within(".rx-entry"),machine=within(".rx-machine")
  const start=within(".rx-start")
  const stageInfo=within(".rx-timing"),back=within(".rx-return"),report=within(".rx-read")
  const slots=within(".rx-strips")
  const unavailable=within(".rx-unavailable")
  let mode="door", current=0, shown=null, waiters=[], rolls=[], drums
  let speaker=null,activeSound=null
  function hush(){
    const source=activeSound,context=speaker
    activeSound=speaker=null
    if(source){
      source.onended=null
      try{source.stop()}catch{}
      try{source.disconnect()}catch{}
    }
    if(context){
      context.onstatechange=null
      try{if(context.state!=="closed")context.close().catch(()=>{})}catch{}
    }
  }
  // A standalone iPhone page may retain a silent context across a lock or
  // navigation. Open one fresh context per start gesture, never on refresh.
  function playEffects(stops,result,token,epoch){
    hush()
    if(!sound())return
    try{
      const AC=window.AudioContext||window.webkitAudioContext
      if(!AC)return
      const context=speaker=new AC({latencyHint:"interactive"})
      const release=()=>{if(speaker===context)hush()}
      const play=()=>{
        if(speaker!==context)return
        if(context.state!=="running"||mode!=="rolling"||shown!==token||document.hidden||!fresh()||
            performance.now()-epoch>500)return release()
        const fx=activeSound=context.createBufferSource()
        fx.buffer=effects(context,stops,result)
        fx.connect(context.destination)
        fx.onended=release
        context.onstatechange=()=>{if(context.state!=="running")release()}
        if(document.hidden||!fresh())return release()
        fx.start(0,Math.max(0,performance.now()-epoch)/1000)
      }
      if(context.state==="running")play()
      else context.resume().then(play).catch(release)
    }catch{hush()}
  }
  function drawSlots(){
    const ns="http://www.w3.org/2000/svg"
    function svg(tag,attributes,parent){
      const node=document.createElementNS(ns,tag)
      for(const [name,val] of Object.entries(attributes))node.setAttribute(name,val)
      parent.append(node)
      return node
    }
    const sheet=svg("svg",{"aria-hidden":"true",width:0,height:0,class:"rx-vectors"},door)
    const defs=svg("defs",{},sheet)
    const gold=svg("linearGradient",{id:"rx-enamel",x1:"0%",x2:"15%",y1:"0%",y2:"100%"},defs)
    for(const [offset,kind] of [[0,"shine"],[.21,"mid"],[.42,"lit"],[.66,"mid"],[1,"low"]]){
      const stop=svg("stop",{offset},gold)
      stop.style.stopColor="var(--rx-"+kind+")"
    }
    const trim=svg("linearGradient",{id:"rx-trim",x1:0,x2:0,y1:0,y2:1},defs)
    for(const [offset,color] of [[0,"#fff8c6"],[.26,"#edaf47"],[.6,"#8f4307"],[.84,"#ffc168"],[1,"#772c05"]]){
      svg("stop",{offset,"stop-color":color},trim)
    }
    const sparkle=svg("pattern",{id:"rx-flecks",width:37,height:45,patternUnits:"userSpaceOnUse"},defs)
    const seed=random(394)
    for(let i=0;i<65;i++){
      svg("circle",{cx:seed()*37,cy:seed()*45,r:.57+seed()*1.55,fill:i%3?"#fffadd":"#481a02",opacity:.09+seed()*.56},sparkle)
    }
    svg("path",{d:"M10 6L11 11L16 12L11 13L10 18L9 13L4 12L9 11ZM25 31L26 34L29 35L26 36L25 39L24 36L21 35L24 34Z",fill:"#fffce7",opacity:.91},sparkle)
    const shapes=[
      "M43 8C20 8 9 25 9 54S19 100 43 100 77 84 77 54 66 8 43 8ZM43 24C52 24 53 36 53 54S52 84 43 84 33 72 33 54 34 24 43 24Z",
      "M37 10H57V78L70 82V98H15V82L30 78V38H14V23Q30 19 37 10Z",
      "M12 43L11 17Q26 7 45 8C63 8 76 18 76 37C76 59 49 65 32 79H54L60 69H76L73 98H10V82C13 67 24 58 39 48C56 37 52 25 42 25C34 25 30 32 29 43Z",
      "M12 38V15Q25 7 43 8C64 8 75 17 75 32Q75 45 61 52Q77 56 77 74C77 93 60 101 41 100Q23 100 9 92L10 68H29Q30 83 41 83C54 83 56 61 41 61H26V44H40C54 44 53 24 42 24Q32 24 30 38Z",
      "M35 10H65V61H77V80H65V98H38V80H8V64ZM39 36L24 61H39Z",
      "M14 9H74L72 30H33L32 42Q39 37 52 38C69 38 77 51 77 68C77 89 63 100 41 100Q24 100 10 92V69H29Q29 83 40 83C57 83 56 54 42 54Q34 54 29 60L10 56Z",
      "M70 33H54Q53 24 45 24Q33 24 33 47Q41 39 51 39C68 39 78 49 78 68C78 88 64 100 43 100C19 100 8 82 8 54C8 24 22 8 46 8Q62 8 72 15ZM43 55C32 55 31 84 43 84C55 84 55 55 43 55Z",
      "M8 10H22L25 15Q36 5 53 10Q68 15 77 8L76 30C60 49 53 70 55 98L23 100C22 77 35 54 55 33C46 37 40 29 34 32Q29 35 29 47H10Z",
      "M8 74Q8 59 23 52Q10 44 11 31C11 15 25 8 43 8C63 8 75 17 75 32Q75 45 62 52Q78 60 78 73C78 92 63 100 43 100C23 100 8 91 8 74ZM43 22C30 22 32 44 43 44C55 44 56 22 43 22ZM43 61C30 61 30 85 43 85C56 85 56 61 43 61Z",
      "M14 75H32Q33 84 41 84Q53 84 53 61Q45 69 35 69C18 69 8 59 8 40C8 20 22 8 43 8C67 8 78 26 78 54C78 84 64 100 40 100Q24 100 14 93ZM43 24C31 24 31 53 43 53C54 53 55 24 43 24Z",
      "M33 19H54V43H78V65H54V89H33V65H8V43H33Z",
      "M9 43H77V65H9Z"
    ]
    shapes.forEach((d,i)=>{
      const g=svg("g",{id:"rx-slot-"+i,"fill-rule":"evenodd","stroke-linejoin":"round"},defs)
      svg("path",{d,transform:"translate(0 3.5)",stroke:"#140a0b","stroke-width":"10",fill:"#401609"},g)
      svg("path",{d,stroke:"url(#rx-trim)","stroke-width":"7",fill:"#210804"},g)
      svg("path",{d,stroke:"#691811","stroke-width":"3.2",fill:"url(#rx-enamel)"},g)
      svg("path",{d,fill:"url(#rx-flecks)"},g)
    })
    // Small original enamel symbols, sized to the same face as the numerals.
    // The at-rest strip is separate from the numeric result drums.
    for(const [id,light,base,edge] of [
      ["ruby","#ffb9a2","#f51532","#76052d"],["leaf","#d3ff75","#58b93a","#13592c"],
      ["brass","#fffad1","#ffbd24","#ad4805"],["lemon","#fffbd1","#ffe943","#ee8e07"]
    ]){
      const gradient=svg("radialGradient",{id:"rx-"+id,cx:".32",cy:".23",r:".79"},defs)
      for(const [offset,color] of [[0,light],[.52,base],[1,edge]])
        svg("stop",{offset,"stop-color":color},gradient)
    }
    const symbol=id=>svg("g",{id:"rx-slot-"+id,"stroke-linejoin":"round","stroke-linecap":"round"},defs)
    const enamel=(g,d,fill,stroke="#ffc755",width=2)=>
      svg("path",{d,fill,stroke,"stroke-width":width},g)
    const bar=symbol("bar")
    for(const y of [16,58]){
      const plaque=svg("g",{transform:"translate(2 "+y+")"},bar)
      svg("rect",{width:82,height:38,rx:6,fill:"#1a0a15",stroke:"url(#rx-trim)","stroke-width":3},plaque)
      svg("path",{"fill-rule":"evenodd",fill:"#ffe297",d:
        "M7 6H18Q31 6 25 18Q33 32 18 32H7ZM14 11V16H17Q23 13 17 11ZM14 21V27H18Q24 24 18 21Z"+
        "M27 32L36 6H46L55 32H47L46 27H36L35 32ZM38 21H44L41 11Z"+
        "M56 6H67Q85 7 73 21L79 32H70L65 23H63V32H56ZM63 12V17H67Q73 14 67 12Z"},plaque)
    }
    const cherries=symbol("cherries")
    enamel(cherries,"M24 68Q53 42 55 16Q51 38 63 57","none","#a9dc58",5)
    enamel(cherries,"M54 18Q24 5 9 34Q39 40 54 18Z","url(#rx-leaf)","#b7ea70")
    for(const [cx,cy] of [[59,68],[26,78]]){
      svg("circle",{cx,cy,r:23,fill:"url(#rx-ruby)",stroke:"#ffb33c","stroke-width":2},cherries)
      enamel(cherries,"M"+(cx-15)+" "+(cy-4)+"q1-8 10-10","none","#fff1d9",5)
    }
    const bell=symbol("bell")
    for(const [cy,r] of [[19,9],[88,12]])
      svg("circle",{cx:43,cy,r,fill:"url(#rx-brass)",stroke:"#ffe09e","stroke-width":3},bell)
    enamel(bell,"M8 79C26 60 6 25 43 23S60 60 78 79Z","url(#rx-brass)","#ffe18a",3)
    enamel(bell,"M14 72Q43 65 72 72L76 80H10Z","#d82c23")
    enamel(bell,"M5 80Q43 74 81 80V89Q43 84 5 89Z","url(#rx-trim)","#ffeaa4",3)
    enamel(bell,"M27 55Q28 39 36 36","none","#fff5c8",5)
    const lemon=symbol("lemon")
    enamel(lemon,"M60 32Q51 4 22 14Q32 37 60 32","url(#rx-leaf)","#b7ea70")
    enamel(lemon,"M9 84Q8 43 54 32Q71 17 73 38Q87 86 30 94Q5 106 9 84Z","url(#rx-lemon)","#fff29d",3)
    enamel(lemon,"M20 71Q24 53 41 47","none","#fffddb",6)
    return (holder,id)=>{
      const face=svg("svg",{viewBox:"0 0 86 112",class:"rx-face","aria-hidden":"true"},holder)
      svg("title",{},face).textContent=id===10?"+":id===11?"−":String(id)
      svg("use",{href:"#rx-slot-"+id},face)
    }
  }
  function createDrums(){
    const setFace=drawSlots()
    const strips=[[7,"bar","lemon"],["bell","cherries",7],["lemon",7,"bar"],
      ["bar","bell","cherries"],["cherries","lemon","bell"]]
    return strips.map((strip,col)=>{
      const reel=document.createElement("span")
      reel.className="rx-reel"
      const drum=document.createElement("span")
      drum.className="rx-drum"
      for(let i=0;i<10;i++){
        const char=document.createElement("span")
        char.className="rx-digit"
        setFace(char,col===0?10+i%2:i)
        char.hidden=true
        drum.appendChild(char)
      }
      reel.appendChild(drum)
      const idle=document.createElement("span")
      idle.className="rx-idle"
      for(const name of strip)setFace(idle,name)
      reel.appendChild(idle)
      slots.appendChild(reel)
      return {reel,drum}
    })
  }
  function disposeReels(){
    waiters.forEach(clearTimeout)
    waiters=[]
    rolls.forEach(id=>cancelAnimationFrame(id))
    rolls=[]
    hush()
    current=0
    shown=null
    stageInfo.textContent=""
    start.hidden=true
    for(const {reel,drum} of drums??[]){
      reel.removeAttribute("data-moving")
      drum.style.visibility="hidden"
      for(const face of drum.children)face.hidden=true
    }
  }
  function resetMachine(){
    disposeReels()
    mode="door"
    door.dataset.view=mode
    entry.hidden=false
    machine.hidden=true
    unavailable.hidden=true
    back.hidden=true
    door.setAttribute("aria-label","Click to enter the slot machine")
    door.removeAttribute("aria-busy")
    report.textContent=""
  }
  function settle(cents){
    mode=current>0?"profit":current<0?"loss":"flat"
    door.dataset.view=mode
    door.removeAttribute("aria-busy")
    const money=Math.abs(current).toLocaleString("en-US")
    const result=(current>0?"Profit of ":current<0?"Loss of ":cents?"Rounds to ":"No change, ")+money+" US dollars"
    door.setAttribute("aria-label",result+". Click to return")
    report.textContent=result
    back.hidden=false
  }
  function showUnavailable(){
    if(mode==="unavailable")return
    disposeReels()
    mode="unavailable"
    door.dataset.view=mode
    entry.hidden=true
    machine.hidden=true
    back.hidden=true
    unavailable.hidden=false
    report.textContent="Session result unavailable"
    door.removeAttribute("aria-busy")
    door.setAttribute("aria-label","Session result unavailable. Click to return")
  }

  function land(drum,digit){
    drum.style.visibility=digit===null?"hidden":"visible"
    if(digit!==null)positionReel(drum,digit)
  }
  function prepare(){
    if(!drums)drums=createDrums()
    disposeReels()
    mode="ready"
    door.dataset.view=mode
    entry.hidden=true
    machine.hidden=false
    start.hidden=false
    door.setAttribute("aria-label","Click to start, reveal the session result")
    report.textContent="Click to start"
  }
  function reveal(session, immediate){
    const quiet=immediate||motionPref.matches
    const plan=reelPlan(session?.cents,quiet)
    if(!plan || !["intraday","close"].includes(session.kind)){showUnavailable();return}
    const {amount,faces,steps,stops}=plan
    const when=session.kind==="intraday"?"Intraday":"Close"
    const label=when+(session.date?" "+session.date.slice(5).replace("-","/"):"")+" · USD"
    disposeReels()
    const token=shown={cents:session.cents,kind:session.kind,date:session.date}
    current=amount
    const values=[current<0?1:0,...Array.from(faces,Number),...Array(4-faces.length).fill(null)]
    entry.hidden=true
    machine.hidden=false
    unavailable.hidden=true
    if(immediate){
      drums.forEach(({drum},i)=>land(drum,values[i]))
      stageInfo.textContent=label
      settle(token.cents)
      return
    }
    mode="rolling"
    stageInfo.textContent=""
    back.hidden=true
    door.dataset.view=mode
    door.setAttribute("aria-busy","true")
    door.setAttribute("aria-label","Reels spinning")
    report.textContent="Reels spinning"
    const epoch=performance.now()
    playEffects(stops,current,token,epoch)
    function after(seconds,fn){
      const timer=setTimeout(()=>{
        if(mode!=="rolling"||shown!==token)return
        // Expiry and a replacement reading supersede even a queued last stop.
        resetMachine.sync()
        if(shown!==token)return
        fn()
      },Math.max(0,seconds*1000-(performance.now()-epoch)))
      waiters.push(timer)
    }
    drums.forEach(({reel,drum},i)=>{
      const stop=stops[4-i]
      const end=Math.round(stop*1.92)*10+(values[i]??0)
      const initial=[5,4,8,1,6][i]
      reel.setAttribute("data-moving","")
      drum.style.visibility=quiet?"hidden":"visible"
      positionReel(drum,initial)
      function roll(){
        const seconds=Math.max(0,(performance.now()-epoch)/1000)
        if(mode!=="rolling"||shown!==token||seconds>=stop)return
        positionReel(drum,initial+(end-initial)*rollDistance(seconds,stop))
        rolls[i]=requestAnimationFrame(roll)
      }
      if(!quiet)roll()
      after(stop,()=>{
        if(rolls[i])cancelAnimationFrame(rolls[i])
        land(drum,values[i])
        reel.removeAttribute("data-moving")
        if(i===0){
          stageInfo.textContent=label
          settle(token.cents)
        }
      })
    })
    // Re-spin one temporary face at a time. The significant reels never move.
    steps.forEach((_,i)=>{
      const col=4-i
      const {reel,drum}=drums[col]
      const at=restartAt(i)
      after(at,()=>{
        reel.setAttribute("data-moving","")
        function respin(){
          const t=Math.max(0,(performance.now()-epoch)/1000-at)
          if(mode!=="rolling"||shown!==token||t>=replaySpan)return
          const progress=rollDistance(t,replaySpan)
          positionReel(drum,values[col]+10*progress,values[col]+9)
          rolls[col]=requestAnimationFrame(respin)
        }
        respin()
      })
      after(at+replaySpan,()=>{
        cancelAnimationFrame(rolls[col])
        land(drum,null)
        reel.removeAttribute("data-moving")
      })
    })
  }
  resetMachine.suspend=()=>{
    if(mode!=="door"&&mode!=="ready")showUnavailable()
  }
  resetMachine.sync=()=>{
    if(mode==="door"||mode==="ready")return
    const session=!document.hidden&&fresh()?readSession():null
    if(shown&&session&&shown.cents===session.cents&&shown.kind===session.kind&&shown.date===session.date)return
    reveal(session,true)
  }
  door.addEventListener("click",()=>{
    if(mode==="door"){if(!document.hidden&&fresh())prepare();return}
    if(mode==="ready"){reveal(!document.hidden&&fresh()?readSession():null,false);return}
    if(mode!=="rolling")resetMachine()
  })
  return resetMachine
}
