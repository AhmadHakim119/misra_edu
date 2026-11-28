/* Compare wording as text; neither variant is automatically treated as correct. */
(function(){
  'use strict';
  const escape=value=>String(value??'').replace(/[&<>"']/g,c=>({'&':'&amp;','<':'&lt;','>':'&gt;','"':'&quot;',"'":'&#39;'}[c]));
  function compare(original,alternate){
    original=String(original??'');alternate=String(alternate??'');
    if(original===alternate)return {originalHTML:escape(original),alternateHTML:escape(alternate),changed:false};
    const a=original.match(/\s+|[\p{L}\p{N}_]+|[^\s\p{L}\p{N}_]/gu)||[],b=alternate.match(/\s+|[\p{L}\p{N}_]+|[^\s\p{L}\p{N}_]/gu)||[];
    if(a.length>600||b.length>600){
      let first=0,last=0;while(first<Math.min(original.length,alternate.length)&&original[first]===alternate[first])first++;
      while(last<Math.min(original.length,alternate.length)-first&&original[original.length-1-last]===alternate[alternate.length-1-last])last++;
      const marked=(text,tag)=>escape(text.slice(0,first))+'<'+tag+'>'+escape(text.slice(first,last?text.length-last:text.length))+'</'+tag+'>'+escape(last?text.slice(-last):'');
      return {originalHTML:marked(original,'del'),alternateHTML:marked(alternate,'ins'),changed:true};
    }
    const cols=b.length+1,dp=new Uint16Array((a.length+1)*cols);
    for(let i=a.length-1;i>=0;i--)for(let j=b.length-1;j>=0;j--)dp[i*cols+j]=a[i]===b[j]?1+dp[(i+1)*cols+j+1]:Math.max(dp[(i+1)*cols+j],dp[i*cols+j+1]);
    let i=0,j=0,left='',right='';
    while(i<a.length||j<b.length){
      if(i<a.length&&j<b.length&&a[i]===b[j]){left+=escape(a[i]);right+=escape(b[j]);i++;j++;}
      else if(i<a.length&&(j===b.length||dp[(i+1)*cols+j]>=dp[i*cols+j+1]))left+='<del>'+escape(a[i++])+'</del>';
      else right+='<ins>'+escape(b[j++])+'</ins>';
    }
    return {originalHTML:left,alternateHTML:right,changed:true};
  }
  window.MisraWordingDiff={compare};
})();
