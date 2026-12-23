// Graba un clip ejecutando el firmware de la M531 (compresor, cola, cabecera, indice y cierre) en el
// emulador de Ghidra. Se sustituyen solo el hardware y el sistema: codificador JPEG (0x15137c), tarjeta
// (0xe8af0 escribe, 0xe8968 mueve), reservas de memoria, caches y registro.
// args: salida.avi clip_real.avi cuadros capacidad audioNativo(cada N cuadros; 0 = nunca) script.srt[,script.srt] traza.txt [parar]
import ghidra.app.script.GhidraScript;
import ghidra.app.emulator.EmulatorHelper;
import ghidra.program.model.address.*; import ghidra.pcode.emulate.*; import ghidra.pcode.pcoderaw.PcodeOpRaw; import ghidra.pcode.memstate.MemoryState;
import java.io.*; import java.math.BigInteger; import java.nio.file.*; import java.util.*; import java.util.regex.*;
public class EmuVideo extends GhidraScript {
  EmulatorHelper e; boolean TR=System.getenv("EMUT")!=null; LinkedList<String> ult=new LinkedList<>(); RandomAccessFile out, src; PrintWriter t; long escritos=0, nEsc=0, maxEsc=0; Map<String,Integer> tams=new TreeMap<>();
  static final long FIN=0x100, SP=0x3f00000, CB=0x200, B=0x3da72c, S=0x3d98c8, D=0x3dbaa0, RING=0x2d50800L; static final int N=0x204c0;
  List<long[]> fr=new ArrayList<>(); int cuadro=0; long capacidad; boolean parar=false; String motivo="";
  int nativo; long audioTotal=0; long[] recorte=new long[2]; int bits=8, canales=1, frec=0; boolean desborda=false;
  Map<Long,String> H=new HashMap<>();
  Address A(long x){return toAddr(x);}
  long r(int n) throws Exception {return e.readRegister("r"+n).longValue()&0xffffffffL;}
  void w(String n,long v) throws Exception {e.writeRegister(n,v&0xffffffffL);}
  byte[] mem(long a,int n) throws Exception {return e.readMemory(A(a),n);}
  long u32(long a) throws Exception {byte[] b=mem(a,4);return (b[0]&255L)|(b[1]&255L)<<8|(b[2]&255L)<<16|(b[3]&255L)<<24;}
  int u16(long a) throws Exception {byte[] b=mem(a,2);return (b[0]&255)|(b[1]&255)<<8;}
  void p32(long a,long v) throws Exception {e.writeMemory(A(a),new byte[]{(byte)v,(byte)(v>>8),(byte)(v>>16),(byte)(v>>24)});}
  void hook(long a,String n){H.put(a,n);e.setBreakpoint(A(a));}
  long call(long f,long... a) throws Exception {
    long sp0=e.readRegister("sp").longValue()&0xffffffffL;
    for(int i=0;i<a.length&&i<8;i++) w("r"+i,a[i]);
    int extra=Math.max(0,a.length-8); long sp=sp0-extra*4-16; for(int i=0;i<extra;i++) p32(sp+i*4,a[8+i]);
    w("sp",sp); w("blink",FIN); e.writeRegister(e.getPCRegister(),f);
    while(true){
      if(TR){ do{ String x=Long.toHexString(e.getExecutionAddress().getOffset())+"("+Long.toHexString(r(0))+" sp"+Long.toHexString(e.readRegister("sp").longValue()&0xffffffffL)+" bl"+Long.toHexString(e.readRegister("blink").longValue()&0xffffffffL)+")"; ult.add(x); if(ult.size()>260) ult.remove(0); if(!e.step(monitor)) break;} while(!H.containsKey(e.getExecutionAddress().getOffset())&&e.getExecutionAddress().getOffset()!=FIN); }
      else e.run(monitor); long pc=e.getExecutionAddress().getOffset();
      if(pc==FIN) break;
      String h=H.get(pc);
      if(pc==0x30720a){ // ld.ab r13,[sp,r13]: el modelo de Ghidra suma el r13 ya cargado; la CPU suma el anterior
        long q=e.readRegister("sp").longValue()&0xffffffffL, d=r(13); w("r13",u32(q)); w("sp",q+d); e.writeRegister(e.getPCRegister(),0x30720e); continue; }
      if(h==null){ String er=e.getLastError(); t.println("PARO en "+Long.toHexString(pc)+" "+er); for(String x:ult) t.println(x); t.flush(); throw new Exception("paro en "+Long.toHexString(pc)+" "+er);}
      long res=atender(h,pc); w("r0",res); e.writeRegister(e.getPCRegister(),e.readRegister("blink").longValue()&0xffffffffL);
    }
    w("sp",sp0); return r(0);
  }
  byte[] cuadroReal(int i) throws Exception {long[] x=fr.get(i%fr.size()); byte[] b=new byte[(int)x[1]]; src.seek(x[0]); src.readFully(b); return b;}
  long atender(String h,long pc) throws Exception {
    if(h.charAt(0)=='g'){int m=Integer.parseInt(h.substring(1)); long q=e.readRegister("sp").longValue()&0xffffffffL; for(int i=m;i>=13;i--){q-=4;p32(q,r(i));} w("sp",q); return r(0);} // guarda r13..rm
    switch(h){ case "u2f": return Float.floatToRawIntBits((float)r(0))&0xffffffffL; case "fdiv": return Float.floatToRawIntBits(F(0)/F(1))&0xffffffffL; case "fmul": return Float.floatToRawIntBits(F(0)*F(1))&0xffffffffL; case "fsub": return Float.floatToRawIntBits(F(0)-F(1))&0xffffffffL; case "f2u": return (long)F(0)&0xffffffffL;
      case "divu": {long x=r(0),y=r(1); w("r1",x%y); return x/y;}
      case "nada": return 0; case "mul": return (r(0)*r(1))&0xffffffffL;
      case "memcpy": {int n=(int)r(2); if(n>0) e.writeMemory(A(r(0)),mem(r(1),n)); return r(0);}
      case "cero": {int n=(int)r(1); if(n>0) e.writeMemory(A(r(0)),new byte[n]); return r(0);}
      case "libre": p32(r(0),capacidad); p32(r(0)+4,0); return 0;
      case "pool": {long id=r(0),a=r(1),b=r(2); if(id==0xb){p32(a,RING);p32(b,0x4b000);} else {p32(a,0x5c9400L);p32(b,0x1e00000L);} t.println("reserva "+Long.toHexString(id)); return 0;}
      case "escribir": {int n=(int)r(2); byte[] b=mem(r(1),n); out.write(b); long q=e.readRegister("r4").longValue()&0xffffffffL; p32(q,n); nEsc++; escritos+=n; maxEsc=Math.max(maxEsc,n);
         String k="n="+n+" dma="+r(3); if(n>=0x1000||nEsc<4) {tams.merge(k,1,Integer::sum);} return 0;}
      case "mover": {long o=r(1); int wh=(int)r(2); if(wh==0) out.seek(o); else if(wh==1) out.seek(out.getFilePointer()+(int)o); else out.seek(out.length()+(int)o); return 0;}
      case "aviso": {long a=r(0),b=r(1); if(a!=0x14&&a!=0x29||b==0) t.println("aviso cuadro "+cuadro+": codigo "+Long.toHexString(a)+" valor "+b); if(a!=0x29&&(a!=0x14||b==0)) {motivo+=" "+Long.toHexString(a);} return 0;}
      case "jpeg": { // codificador: r2 destino, r3 -> tamano; deja FFD8 + resto, del tamano objetivo S+0x44
         byte[] j=cuadroReal(cuadro); int cab=(int)u32(S+0xd8); int obj=(int)u32(S+0x44); int tot=Math.max(j.length,obj&~7);
         byte[] k=new byte[tot-cab]; int cuerpo=j.length-cab-2; // cuerpo sin EOI
         System.arraycopy(j,cab,k,0,cuerpo); Arrays.fill(k,cuerpo,k.length-2,(byte)0xff); k[k.length-2]=(byte)0xff; k[k.length-1]=(byte)0xd9; k[0]=(byte)0xff;k[1]=(byte)0xd8;
         long corr=u32(e.readRegister("sp").longValue()&0xffffffffL); // 0x7294a: el destino va 3 bytes corrido y el corrimiento es el 9.o argumento
         e.writeMemory(A(r(2)-corr),k); p32(r(3),k.length); return 0;}
      case "audio": { // 0x11f00c(dst,bytes): copia por Java con lo leido en el codigo; el native corre cada N cuadros
         long dst=r(0); int n=(int)r(1); if(bits==16){int c=n/2, i=(int)u32(D+0x30); byte[] b=new byte[c*2]; int q=0; while(q<c){int m=Math.min(c-q,N-i); System.arraycopy(mem(RING+2L*i,2*m),0,b,2*q,2*m); q+=m; i=(i+m)%N;} e.writeMemory(A(dst),b);} p32(D+0x34,bits==16?n/2:n); return 0;}
    } throw new Exception("gancho "+h);
  }
  void script(String ruta) throws Exception {
    Map<String,Long> v=new HashMap<>(); TreeMap<Integer,String> L=new TreeMap<>();
    for(String l:Files.readAllLines(Paths.get(ruta))){l=l.trim(); Matcher m=Pattern.compile("(\\d+) (.*)").matcher(l); if(m.matches()) L.put(Integer.parseInt(m.group(1)),m.group(2));}
    Integer k=L.firstKey(); t.println("script "+new File(ruta).getName());
    while(k!=null){ String s=L.get(k); Integer sig=L.higherKey(k); Matcher m;
      if(s.equals("END")) {t.println("  fin en linea "+k); break;}
      if((m=Pattern.compile("FOREIGN (\\w) = Run_SpecifyFunc\\(([^)]*)\\)").matcher(s)).matches()){String[] p=m.group(2).split(","); long[] a=new long[Integer.parseInt(p[1].trim())]; for(int i=0;i<a.length;i++) a[i]=Long.parseLong(p[3+i].trim()); v.put(m.group(1),call(Long.parseLong(p[0].trim()),a));}
      else if((m=Pattern.compile("LOG_PRINT VERIFY (\\w)").matcher(s)).matches()) t.println("  VERIFY: "+v.get(m.group(1)));
      else if((m=Pattern.compile("IF (\\w) == (\\d+) THEN (\\d+)").matcher(s)).matches()){ if(v.get(m.group(1))==Long.parseLong(m.group(2))) sig=Integer.parseInt(m.group(3)); }
      k=sig; }
  }
  public void run() throws Exception {
    String[] a=getScriptArgs(); t=new PrintWriter(new FileWriter(a[6]),true); capacidad=Long.parseLong(a[3]); nativo=Integer.parseInt(a[4]); int cuadros=Integer.parseInt(a[2]); int atasco=a.length>7?Integer.parseInt(a[7]):-1;
    if(currentProgram.getMemory().getBlock(A(0x72350))==null) return;
    e=new EmulatorHelper(currentProgram); src=new RandomAccessFile(a[1],"r"); new File(a[0]).delete(); out=new RandomAccessFile(a[0],"rw");
    // cuadros reales
    long o=12, fin=src.length(); byte[] h=new byte[12];
    while(o+12<fin){src.seek(o);src.readFully(h); String id=new String(h,0,4,"ISO-8859-1"); long n=(h[4]&255L)|(h[5]&255L)<<8|(h[6]&255L)<<16|(h[7]&255L)<<24; if(id.equals("LIST")&&new String(h,8,4).equals("movi")){long q=o+12,f=o+8+n; while(q+8<f&&fr.size()<300){src.seek(q);src.readFully(h); String c=new String(h,0,4,"ISO-8859-1"); n=(h[4]&255L)|(h[5]&255L)<<8|(h[6]&255L)<<16|(h[7]&255L)<<24; if(c.equals("00dc")) fr.add(new long[]{q+8,n}); q+=8+n+(n&1);} break;} o+=8+n+(n&1);}
    t.println("cuadros reales "+fr.size());
    e.registerCallOtherCallback("norm",new BreakCallBack(){public boolean pcodeCallback(PcodeOpRaw op){ // NORM de ARC: bits de signo repetidos
      MemoryState m=emulate.getMemoryState(); int x=(int)m.getValue(op.getInput(1)); int y=x<0?~x:x; m.setValue(op.getOutput(),y==0?31:Integer.numberOfLeadingZeros(y)-1); return true;}});
    w("sp",SP); e.setBreakpoint(A(FIN));
    for(long x:new long[]{0x601a4,0x139d5c,0x139da8,0xdc184,0x11cd14,0xe886c,0xe8b68,0x120f00,0x65d48,0x65d6c,0x65d90,0x75768,0x601d0,0x24e140}) hook(x,"nada");
    if(System.getenv("RAPIDO")!=null){ hook(0x30825c,"u2f"); hook(0x308814,"fdiv"); hook(0x308368,"fmul"); hook(0x308abc,"f2u"); hook(0x308ecc,"fsub"); hook(0x3086f0,"divu"); hook(0x30715c,"g15"); hook(0x307158,"g16"); hook(0x307154,"g17"); hook(0x307150,"g18"); hook(0x30714c,"g19"); hook(0x307148,"g20"); hook(0x307144,"g21"); hook(0x307140,"g22"); hook(0x30713c,"g23"); }
    hook(0x30720aL,"r13"); hook(0x3086cc,"mul"); hook(0x48120,"memcpy"); hook(0x4810c,"cero"); hook(0xdf754,"libre"); hook(0x7574c,"pool"); hook(0xe8af0,"escribir"); hook(0xe8968,"mover"); hook(CB,"aviso"); hook(0x15137c,"jpeg");
    // entrada al modo video: 640x480 con audio (lo demas queda como en el volcado)
    p32(B+0x30,640); p32(B+0x34,480); p32(B+4,1);
    if(!a[5].equals("-")) for(String s:a[5].split(",")) script(s);
    long rr=call(0xdf234,7,CB); t.println("0xdf234 -> "+Long.toHexString(rr)); if(rr!=0) throw new Exception("no empezo a grabar");
    bits=u16(D+0x18); frec=(int)u32(B+0x20); canales=(mem(B+0x2a,1)[0]==1)?2:1;
    t.printf("bits %d frecuencia %d canales %d; orden de bytes D+0x64=%d; bloques de cola %d; objetivo cuadro %d video %d; B/s %d; audio B/s %d; limite s %d; capacidad %d%n",bits,frec,canales,mem(D+0x64,1)[0],u16(S+4),u32(S+0x24),u32(S+0x44),u32(S+0x20),u32(S+0x5c),u32(S+0x4c),u32(S+0xb8+0x8)==0?0:u32(0x3d9944+0x44));
    if(System.getenv("CODEC")!=null){ long[] R={0xff66000L,0xff66004L,0xff66008L,0xff66018L,0xfed0004L,0xfed0010L,0xfed0014L,0xfed0018L,0xfed0058L,0xfed005cL,0xfed0060L,0xfed0064L,0xfed0068L,0xfed006cL}; for(long x:R) e.writeMemory(A(x),new byte[]{0,0});
      hook(0x2a8d18,"nada"); hook(0x1d0e1c,"nada"); hook(0xe0f0c,"nada"); hook(0x145050,"nada"); t.println("0x58628 -> "+Long.toHexString(call(0x58628))); StringBuilder z=new StringBuilder(); for(long x:R) z.append(Long.toHexString(x)+"="+Integer.toHexString(u16(x))+" "); t.println("codec: "+z); }
    // relleno conocido en lo que la reserva del indice deja sin usar: nadie debe tocarlo
    long rIni=u32(0x3dc48c+0xc), rLib=rIni+0x19003c, rFin=u32(0x49607c+4); byte[] pat=new byte[(int)(rFin-rLib)]; Arrays.fill(pat,(byte)0xa5); e.writeMemory(A(rLib),pat);
    p32(SP+0x110,0); p32(D+0x30,0); p32(D+0x2c,0);
    call(0x11f11c,1,0,0);
    double fps=1e6/33377.0; long T=0; long v=0; int max=bits==16?N:0x40980; long err=0; long ini=System.currentTimeMillis(); double fase=0; int libresMin=99; boolean pinta=bits==16;
    int usados;
    for(cuadro=0;cuadro<cuadros;cuadro++){
      long T2=Math.round((cuadro+1)/fps*frec)*canales; int d=(int)(T2-T);
      if(pinta){byte[] b=new byte[2*d]; for(int i=0;i<d;i++){int s=(int)Math.round(12000*Math.sin(2*Math.PI*1000.0*((T+i)/canales)/frec)); b[2*i]=(byte)s; b[2*i+1]=(byte)(s>>8);} int i0=(int)(T%N); int m=Math.min(d,N-i0); e.writeMemory(A(RING+2L*i0),Arrays.copyOf(b,2*m)); if(m<d) e.writeMemory(A(RING),Arrays.copyOfRange(b,2*m,2*d)); }
      T=T2; v=(v+d)%(max+1);
      if(nativo>0&&cuadro%nativo<2) {if(H.remove(0x11f00cL)!=null) e.clearBreakpoint(A(0x11f00c));} else hook(0x11f00c,"audio");
      err=call(0x73414,1,v,0x36,1);
      if(err!=0){t.println("0x73414 -> "+Long.toHexString(err)+" en el cuadro "+cuadro); break;}
      if(atasco<0||cuadro<atasco) vaciar();
      if(cuadro%2000==1999){t.printf("cuadro %d, %d B, %.0f s%n",cuadro+1,out.length(),(System.currentTimeMillis()-ini)/1e3);} if(monitor.isCancelled()) return;
    }
    p32(B+0x14,err);
    // parada como 0xdf80c: ultimo audio si falta, cierre de la cola y vaciado; luego 0xdfb6c
    if(call(0x72694)<call(0x7268c)) call(0x73414,0,v,0x36,1);
    call(0x736f4); int g=0; while(vaciar()&&g++<100);
    long pos=out.length(); t.println("datos escritos antes del cierre: "+pos+"; cuadros "+u32(S+0x48)+"; bytes de audio "+u32(S+0x60));
    out.seek(pos); long rc=call(0xdfb6c,u32(SP+0x110)); t.println("0xdfb6c -> "+Long.toHexString(rc)+"; tamano final "+out.length()+"; avisos:"+motivo+"; escrituras "+nEsc+" (mayor "+maxEsc+")"); t.println("escrituras por tamano "+tams);
    byte[] que=mem(rLib,pat.length); t.println("reserva del indice "+(rFin-rIni)+" B, sin usar "+pat.length+" B, intacta: "+Arrays.equals(que,pat));
    out.close(); t.printf("listo en %.0f s%n",(System.currentTimeMillis()-ini)/1e3); t.close();
  }
  float F(int n) throws Exception {return Float.intBitsToFloat((int)r(n));}
  boolean vaciar() throws Exception { boolean hizo=false; while(true){ long sz=SP+0x100; long b=call(0x736b8,sz); if(b==0) return hizo; long n=u32(sz); long rc=call(0x14f97c,b,n,7,SP+0x110); if(rc!=0) throw new Exception("0x14f97c "+Long.toHexString(rc)); call(0x736c8); hizo=true; } }
}
