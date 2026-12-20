// Runs entirely in the sandboxed document. The player has no host bindings.
(() => {
  if (window === top) return;
  const icon = {
    back: 'M6 5v14M19 5l-10 7 10 7z',
    next: 'M18 5v14M5 5l10 7-10 7z',
    play: 'M7 4v16l13-8z', pause: 'M6 5h4v14H6zM14 5h4v14h-4z',
    reset: 'M4 10a8 8 0 1 1 1 7M4 4v6h6',
    edit: 'M4 16L16 4l4 4L8 20H4zM14 6l4 4'
  };
  function symbol(name) {
    return `<svg width="17" height="17" viewBox="0 0 24 24" aria-hidden="true"><path
      stroke="currentColor" fill="${['reset','edit'].includes(name) ? 'none' : 'currentColor'}"
      stroke-linecap="round" stroke-linejoin="round" stroke-width="1.7" d="${icon[name]}"/></svg>`;
  }
  function player(container, frames, draw) {
    if (!frames.length) throw new Error('Expected at least one frame');
    container.innerHTML = `<div class="hs-stage"></div><div class="hs-caption" aria-live="polite"></div>
      <div class="hs-playback">
      <button title="Previous step" aria-label="Previous step">${symbol('back')}</button>
      <button class="primary"></button>
      <button title="Next step" aria-label="Next step">${symbol('next')}</button>
      <input type="range" min="0" max="${frames.length-1}" aria-label="Step">
      <span class="hs-position"></span>
      <select aria-label="Playback speed"><option value="1800">0.5×</option><option value="900" selected>1×</option><option value="450">2×</option></select>
      <button title="Reset" aria-label="Reset">${symbol('reset')}</button></div>`;
    const [stage, caption, controls] = container.children;
    const [back, play, next, range, position, speed, reset] = controls.children;
    const last = frames.length - 1;
    let index = 0, timer;
    function playback(on) {
      clearInterval(timer);
      timer = on ? setInterval(() => show(index + 1), Number(speed.value)) : null;
      play.innerHTML = symbol(on ? 'pause' : 'play');
      play.title = on ? 'Pause' : 'Play';
      play.setAttribute('aria-label', play.title);
    }
    function show(i) {
      index = Math.max(0,Math.min(last,i));
      if (index === last) playback(false);
      back.disabled = reset.disabled = index === 0;
      next.disabled = index === last;
      play.disabled = !last;
      range.value = index;
      range.style.setProperty('--progress', (100 * index / (last || 1)) + '%');
      position.textContent = (index + 1) + ' / ' + frames.length;
      caption.textContent = frames[index].caption || '';
      draw(stage, frames[index], index);
    }
    function seek(i) { playback(false); show(i); }
    play.onclick = () => {
      if (index === last) show(0);
      playback(!timer);
    };
    speed.onchange = () => playback(!!timer);
    back.onclick = () => seek(index - 1);
    next.onclick = () => seek(index + 1);
    reset.onclick = () => seek(0);
    range.oninput = () => seek(+range.value);
    let lastWidth = stage.clientWidth;
    const resize = new ResizeObserver(() => {
      if (stage.clientWidth === lastWidth) return;
      lastWidth = stage.clientWidth;
      draw(stage, frames[index], index);
    });
    resize.observe(stage);
    seek(0);
    return {seek, pause: () => playback(false), destroy() { clearInterval(timer); resize.disconnect(); }};
  }
  window.Hermes = {player};

  function mergeSteps(input) {
    const frames = [{tree:input, phase:'Split into single values', count:0,
      caption:'Split each list in two until every list holds one value. A single value is already sorted.'}];
    let count = 0;
    function sort(run, start = 0) {
      if (run.length < 2) return run;
      const mid = Math.floor(run.length / 2);
      if (run !== input) {
        frames.push({tree:input, phase:'Split the highlighted list', count, start, length:run.length,
          caption:'Split [' + run.join(', ') + '] into [' + run.slice(0,mid).join(', ') +
                  '] and [' + run.slice(mid).join(', ') + '].'});
      }
      const a = sort(run.slice(0,mid), start), b = sort(run.slice(mid), start + mid);
      const out = [];
      let i = 0, j = 0;
      const phase = run.length === input.length ? 'Final merge' : 'Merge sorted lists';
      const snap = (caption, source) => frames.push({a,b,i,j,out:out.slice(),phase,count,caption,source});
      snap('Compare the first available value in each list. The smaller one goes next.');
      while (i < a.length || j < b.length) {
        const x = a[i], y = b[j];
        const left = y === undefined || (x !== undefined && x <= y);
        const chosen = left ? a[i++] : b[j++];
        out.push(chosen);
        let text;
        if (x === undefined || y === undefined) {
          text = 'The ' + (left ? 'right' : 'left') + ' list is empty. Bring down ' + chosen + '.';
        } else {
          count++;
          text = x === y ? 'Both values are ' + x + '. Take the left one first to preserve their order.'
            : chosen + ' is smaller than ' + (left ? y : x) + '. Move ' + chosen + ' into the next open slot.';
        }
        snap(text, left ? 'left' : 'right');
      }
      return out;
    }
    const result = sort(input);
    frames.push({result, count, phase:'Sorted', caption:'All ' + result.length + ' values are in order after ' + count + ' comparisons.'});
    return frames;
  }

  function bubbleSteps(input) {
    const a = input.slice(), frames = [];
    let count = 0, swaps = 0, end = a.length - 1;
    function snap(caption, pair = -1, moved = false, sortedEnd = end) {
      frames.push({bars:a.slice(), end:sortedEnd, pair, moved, count, caption,
                   phase:'Pass ' + (a.length - end) + ' · ' + swaps + (swaps === 1 ? ' swap' : ' swaps')});
    }
    snap('Compare neighbors from left to right. Each pass puts the largest remaining value in place.');
    for (; end > 0; end--) {
      let changed = false;
      for (let i=0; i<end; i++) {
        const x = a[i], y = a[i+1];
        count++;
        if (x > y) {
          [a[i],a[i+1]] = [y,x];
          changed = true;
          swaps++;
          snap(x + ' is larger than ' + y + '. Swap them so ' + x + ' moves right.', i, true);
        } else snap(x + ' ≤ ' + y + '. Keep this pair in order.', i);
      }
      if (!changed) break;
      snap(a[end] + ' is in its final position. The next pass can skip it.', -1, false, end - 1);
    }
    frames.push({result:a.slice(), count, phase:'Sorted', caption:'Finished after ' + count + ' comparisons and ' + swaps + ' swaps.'});
    return frames;
  }

  // Coordinates are in CSS pixels, keeping type legible at narrow widths.
  function diagram(stage, frame) {
    const w = stage.clientWidth || 600, center = w / 2;
    const h = Math.min(340, Math.max(228, Math.round(w * .39)));
    const color = key => 'var(--' + key + ')';
    let s = '';
    function label(x,y,text,key='muted',size=13,weight=550) {
      s += `<text x="${x}" y="${y}" text-anchor="middle" dominant-baseline="central" fill="${color(key)}" font-size="${size}" font-weight="${weight}">${text}</text>`;
    }
    function link(x,y,x2,y2,key='line',width=1.6) {
      const m=(y+y2)/2;
      s += `<path d="M${x} ${y} C${x} ${m},${x2} ${m},${x2} ${y2}" stroke="${color(key)}" stroke-width="${width}" fill="none"/>`;
    }
    function tile(x,y,d,n,key,mode='normal') {
      const c=color(key), r=Math.min(10,d*.22);
      const strong=mode==='strong', empty=n===undefined;
      s+=`<g opacity="${mode==='used'?.55:1}"><rect x="${x-d/2}" y="${y-d/2}" rx="${r}" width="${d}" height="${d}" fill="${empty?'none':c}" fill-opacity="${strong?1:.12}" stroke="${c}" stroke-opacity="${empty?.55:.65}" ${empty?'stroke-dasharray="4 4"':''}/>`;
      if (!empty) label(x,y,n,strong?'bg':key,Math.min(21,d*(String(n).length>2?.42:.51)),650);
      s+='</g>';
    }
    const pos=(x,n,k,step)=>x+(k-(n-1)/2)*step;
    if (frame.tree) {
      const levels=Math.ceil(Math.log2(frame.tree.length));
      const gap=(h-56)/levels;
      const d=Math.min(41,gap*.68,w/frame.tree.length*.72);
      function branch(a,lo,hi,depth,key,start=0,child=false) {
        const focus=start===frame.start && a.length===frame.length;
        const muted=frame.start!==undefined && !focus && !child;
        const x=(lo+hi)/2,y=28+depth*gap;
        if (a.length>1) {
          const mid=Math.floor(a.length/2), cut=lo+(hi-lo)*mid/a.length;
          for(const [part,l,r,k] of [[a.slice(0,mid),lo,cut,'left'],[a.slice(mid),cut,hi,'right']]) {
            link(x,y+d/2,(l+r)/2,y+gap-d/2, focus||key==='fg'?k:'line',focus?2.6:1.5);
            branch(part,l,r,depth+1,depth===0||focus?k:key,start+(l===lo?0:mid),focus);
          }
        }
        s += muted ? '<g opacity=".28">' : '<g>';
        a.forEach((n,i)=>tile(pos(x,a.length,i,d*1.13),y,d,n,focus?'warm':key,
          focus||child||a.length===1?'strong':'normal'));
        s += '</g>';
      }
      branch(frame.tree,2,w-2,0,'fg');
    } else if(frame.result) {
      const a=frame.result, step=Math.min(68,(w-12)/a.length);
      label(center,h*.27,'Sorted array','good',15);
      a.forEach((n,i)=>tile(pos(center,a.length,i,step),h*.53,step*.85,n,'good','strong'));
    } else if(frame.bars) {
      const a=frame.bars, step=Math.min(75,(w-12)/a.length);
      const lo=Math.min(0,...a), span=Math.max(1,Math.max(...a)-lo);
      a.forEach((n,i)=>{
        const x=pos(center,a.length,i,step);
        const height=26+(h-99)*(n-lo)/span;
        const pair=frame.pair>=0 && (i===frame.pair || i===frame.pair+1);
        const key=i>frame.end?'good':pair?'warm':'left';
        s+='<g>';
        s+=`<rect x="${x-step*.36}" y="${h-36-height}" width="${step*.72}" height="${height}" rx="6" fill="${color(key)}" opacity="${pair?.95:.62}"/>`;
        label(x,h-54-height,n,key,17,650);
        if (i>frame.end) label(x,h-18,'✓',key);
        if (pair && frame.moved) {
          label(x,h-18,i===frame.pair?'←':'→',key,19);
          s+=`<animateTransform attributeName="transform" type="translate" from="${i===frame.pair?step:-step} 0" to="0 0" dur=".31s"/>`;
        }
        s+='</g>';
      });
    } else {
      const {a,b,i,j,out,source}=frame, total=a.length+b.length;
      const step=Math.min(58,(w-16)/(total+1)),d=step*.86;
      const x1=center-(b.length+1)*step/2,x2=center+(a.length+1)*step/2;
      const y=h*.29, dest=h*.76;
      const slot=k=>pos(center,total,k,step);
      const row=(run,used,x,key,name)=>{
        label(x,y-d/2-19,name,key,13);
        run.forEach((n,k)=>tile(pos(x,run.length,k,step),y,d,n,key,k<used?'used':k===used?'strong':'normal'));
      };
      row(a,i,x1,'left','Left');
      row(b,j,x2,'right','Right');
      let dx=0;
      if(source){
        const left=source==='left';
        const x=left?pos(x1,a.length,i-1,step):pos(x2,b.length,j-1,step);
        const target=slot(out.length-1);
        dx=x-target;
        link(x,y+d/2,target,dest-d/2-6,source,2);
        s+=`<path d="M${target-5} ${dest-d/2-9}l5 7 5-7" fill="${color(source)}"/>`;
      } else {
        link(pos(x1,a.length,0,step),y+d/2,slot(0),dest-d/2,'left');
        link(pos(x2,b.length,0,step),y+d/2,slot(0),dest-d/2,'right');
      }
      for(let k=0;k<total;k++){
        const latest=k===out.length-1;
        s+='<g>';
        tile(slot(k),dest,d,out[k],latest?source:'muted',latest?'strong':'normal');
        if(latest) s+=`<animateTransform attributeName="transform" type="translate" from="${dx} ${y-dest}" to="0 0" dur=".33s"/>`;
        s+='</g>';
      }
      label(center,dest+d/2+18,'Merged output');
    }
    if(matchMedia('(prefers-reduced-motion: reduce)').matches) s=s.replace(/<animateTransform[^>]*\/>/g,'');
    stage.innerHTML=`<svg role="img" viewBox="0 0 ${w} ${h}" height="${h}">${s}</svg>`;
  }

  class Sort extends HTMLElement {
    connectedCallback() {
      const algorithm = this.getAttribute('algorithm');
      if(!['merge','bubble'].includes(algorithm)) {
        this.textContent = 'This player supports merge sort and bubble sort.';
        return;
      }
      const merge=algorithm==='merge';
      const initial=this.getAttribute('values') || '5,3,8,4,2';
      this.innerHTML=`<div class="hs-top"></div><div class="hs-error" role="alert"></div><div></div>`;
      const [header,error,box]=this.children;
      let current, input;
      const edit=()=>{
        this.player?.pause();
        header.innerHTML='<div class="hs-edit"><input aria-label="Array values"><button>Apply</button><button>Cancel</button></div>';
        const [field,apply,cancel]=header.firstChild.children;
        field.value=input ? input.join(', ') : initial;
        cancel.hidden=!input;
        field.select();
        apply.onclick=()=>build(field.value);
        cancel.onclick=()=>{if (!current) return; error.textContent=''; title();};
        field.onkeydown=e=>{
          if(e.key==='Enter') apply.click();
          if(e.key==='Escape' && !cancel.hidden) cancel.click();
        };
      };
      const title=()=>{
        if (!current) return;
        header.innerHTML=`<strong>${current.phase}</strong><span>${current.count} comparison${current.count===1?'':'s'}</span><button>${symbol('edit')} Edit</button>`;
        header.lastChild.onclick=edit;
      };
      function parse(str) {
        const items=str.trim().replace(/^,+|,+$/g,'').split(/[,\s]+/).filter(Boolean);
        if(items.length>=2 && items.length<=10 && items.every(x=>/^-?\d{1,2}$/.test(x))) return items.map(Number);
      }
      const build=str=>{
        const values=parse(str);
        if (!values) {
          error.textContent='Enter 2–10 integers between −99 and 99, separated by commas.';
          if(!input) edit();
          return;
        }
        input=values;
        error.textContent='';
        this.player?.destroy();
        header.replaceChildren();
        this.player=player(box,(merge?mergeSteps:bubbleSteps)(input),(stage,frame)=>{
          current=frame;
          if(!header.querySelector('input')) title();
          diagram(stage,frame);
        });
      };
      build(initial);
    }
    disconnectedCallback(){this.player?.destroy();}
  }
  customElements.define('hermes-sort', Sort);
})();
