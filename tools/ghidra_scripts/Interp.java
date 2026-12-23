// Corre el intérprete de scripts DE FÁBRICA (0x1078d8) dentro del emulador P-code de Ghidra. Sólo se
// simulan la tarjeta (abrir, crear, leer, escribir, cerrar), la espera 0xdebf8 y dos huecos de la
// definición ARC de Ghidra (`norm` y `ld.ab r13,[sp,r13]`); lo demás es el código de la cámara.
// Uso: -postScript Interp.java imagen.bin lista.txt    renglones: salida|carpeta_Batch|escenario
//   escenario: - o una lista con comas de   dir:ancho:valor    valor previo en RAM (hex)
//                                           En:dir:ancho:valor lo pone al terminar la espera n
//                                           Xdir               las escrituras a dir se pierden
import ghidra.app.script.GhidraScript;
import ghidra.app.emulator.EmulatorHelper;
import ghidra.program.model.address.*;
import ghidra.pcode.emulate.BreakCallBack; import ghidra.pcode.pcoderaw.PcodeOpRaw;
import java.io.*; import java.nio.file.*; import java.util.*;
public class Interp extends GhidraScript {
  EmulatorHelper e; PrintWriter o;
  long r(String n) throws Exception { return e.readRegister(n).longValue() & 0xffffffffL; }
  void w(String n,long v) throws Exception { e.writeRegister(n,v); }
  byte[] rd(long a,int n) throws Exception { return e.readMemory(toAddr(a),n); }
  void wr(long a,byte[] b) throws Exception { e.writeMemory(toAddr(a),b); }
  long r32(long a) throws Exception { byte[] b=rd(a,4); return (b[0]&255L)|(b[1]&255L)<<8|(b[2]&255L)<<16|(b[3]&255L)<<24; }
  void wn(long a,int n,long v) throws Exception { byte[] b=new byte[n]; for(int i=0;i<n;i++) b[i]=(byte)(v>>(8*i)); wr(a,b); }
  String cs(long a) throws Exception { StringBuilder s=new StringBuilder(); byte[] q=rd(a,300); for(int i=0;i<300;i++){ int c=q[i]&255; if(c==0)break; s.append((char)c);} return s.toString(); }
  static String base(String p){ int i=Math.max(p.lastIndexOf('\\'),p.lastIndexOf('/')); return p.substring(i+1).toUpperCase(); }
  public void run() throws Exception {
    byte[] img=Files.readAllBytes(Paths.get(getScriptArgs()[0]));
    for(String l:Files.readAllLines(Paths.get(getScriptArgs()[1]))) if(!l.isBlank()) corre(img,l.split("\\|"));
  }
  // un renglón de la lista: salida|carpeta_Batch|escenario
  void corre(byte[] img,String[] a) throws Exception {
    o=new PrintWriter(new FileWriter(a[0]),true);
    Map<String,byte[]> fs=new TreeMap<>();
    for(File f:new File(a[1]).listFiles()) if(f.isFile()) fs.put(f.getName().toUpperCase(),Files.readAllBytes(f.toPath()));
    Map<String,ByteArrayOutputStream> out=new LinkedHashMap<>();
    Map<Long,Object[]> fds=new HashMap<>(); long nfd=0x40;
    e=new EmulatorHelper(currentProgram);
    wr(0,img);   // código de fábrica + datos del volcado
    e.registerCallOtherCallback("norm", new BreakCallBack(){ public boolean pcodeCallback(PcodeOpRaw op){ // NORM del ARC: bits de signo repetidos
      int x=(int)emulate.getMemoryState().getValue(op.getInput(1)); int y=x<0?~x:x;
      emulate.getMemoryState().setValue(op.getOutput(), y==0?31:Integer.numberOfLeadingZeros(y)-1); return true; }});
    final long FIN=0x7f0000, PILA=0x7e0000, MONT=0x700000, RUTA=0x7c0000, INI=0x48000, TAM=0x4b8000;
    List<long[]> tras=new ArrayList<>(); Set<Long> sorda=new HashSet<>();
    if(a.length>2 && !a[2].equals("-")) for(String s:a[2].split(",")){
      if(s.startsWith("X")){ sorda.add(Long.parseLong(s.substring(1),16)); continue; }
      long at=0; if(s.startsWith("E")){ at=Long.parseLong(s.substring(1,s.indexOf(':'))); s=s.substring(s.indexOf(':')+1);}
      String[] p=s.split(":"); long[] v={at,Long.parseLong(p[0],16),Long.parseLong(p[1]),Long.parseLong(p[2],16)};
      if(at==0) wn(v[1],(int)v[2],v[3]); else tras.add(v); }
    byte[] antes=rd(INI,(int)TAM);
    wr(RUTA,"B:\\Batch\\BatchScripts.txt\0".getBytes());
    wr(RUTA+0x40,"B:\\Batch\\\0".getBytes());
    long[] hooks={0x10669c,0x106604,0x10678c,0x106814,0x106764,0xdebf8,0x4b4e0,0x198adc,0x3031dc,0x198bbc,0x2e8a84,0x736e6,0x13f09a,0x6e0b0,0x1b0654,0x30720a,0x65d90,0x18a414,0x18a4ec,0x186ad8,FIN};
    Set<Long> hs=new HashSet<>(); for(long h:hooks){ hs.add(h); }
    // 0x19a008(búfer, 0x20000)
    w("sp",PILA); w("r0",MONT); w("r1",0x20000); w("blink",FIN); w(e.getPCRegister().getName(),0x19a008);
    long n=0, esperas=0, us=0; boolean arranco=false, parar=false; long tope=400000000L;
    long lect=0; long t0=System.currentTimeMillis();
    while(!parar && n<tope){
      if(!e.step(monitor)){ o.println("FALLO "+e.getLastError()+" pc "+Long.toHexString(e.getExecutionAddress().getOffset())); break; }
      n++;
      long pc=e.getExecutionAddress().getOffset();
      while(hs.contains(pc) && !parar){
        long bl=r("blink"), r0=r("r0"), r1=r("r1"), r2=r("r2"), r4=r("r4"); boolean vuelve=true;
        if(pc==FIN){ if(!arranco){ arranco=true; w("sp",PILA); w("r0",RUTA+0x40); w("blink",FIN); w(e.getPCRegister().getName(),0x1078d8); pc=0x1078d8; o.println("# arranca"); continue; } o.println("# FIN n="+n); parar=true; break; }
        if(pc==0x30720a){ // ld.ab r13,[sp,r13]: Sleigh suma a sp el r13 ya cargado; el ARC suma el anterior
          long i=r("r13"), sp=r("sp"); w("r13",r32(sp)); w("sp",sp+i); w(e.getPCRegister().getName(),0x30720e); pc=0x30720e; continue; }
        if(pc==0x10669c||pc==0x106604){ String p=cs(r0), b=base(p); boolean crea=pc==0x106604;
          if(lect>0){ o.println(n+" LEE_BYTES "+lect); lect=0; }
          if(crea) out.put(b,new ByteArrayOutputStream());
          byte[] c=crea?null:(out.containsKey(b)?out.get(b).toByteArray():fs.get(b));
          boolean hay=crea||c!=null; o.println(n+(crea?" CREA ":" ABRE ")+p+(hay?"":" (no existe)"));
          if(hay){ long fd=nfd++; fds.put(fd,new Object[]{b,c,0}); wn(r2,4,fd); w("r0",0);} else w("r0",0x3006); }
        else if(pc==0x10678c){ Object[] f=fds.get(r0); byte[] c=(byte[])f[1]; int q=(Integer)f[2]; int k=(int)Math.min(r2,c.length-q);
          if(k>0) wr(r1,Arrays.copyOfRange(c,q,q+k)); f[2]=q+k; wn(r4,4,k); lect++; w("r0",0); }
        else if(pc==0x106814){ Object[] f=fds.get(r0); byte[] c=rd(r1,(int)r2); out.get((String)f[0]).write(c); wn(r4,4,r2);
          if(lect>0){ o.println(n+" LEE_BYTES "+lect); lect=0; }
          o.println(n+" ESCRIBE "+f[0]+" "+r2+" "+new String(c).trim().replace('\n','|').replace('\r','|')); w("r0",0); }
        else if(pc==0x106764){ long fd=r32(r0); Object[] f=fds.remove(fd); if(lect>0){ o.println(n+" LEE_BYTES "+lect); lect=0; }
          o.println(n+" CIERRA "+(f==null?"?":f[0])); wn(r0,4,0xffffffffL); w("r0",0); }
        else if(pc==0xdebf8){ esperas++; us+=r0; o.println(n+" ESPERA "+r0); for(long[] v:tras) if(v[0]==esperas) { wn(v[1],(int)v[2],v[3]); o.println(n+" CAMBIA "+Long.toHexString(v[1])+" "+Long.toHexString(v[3])); } }
        else if(pc==0x4b4e0){ o.println(n+" CPU_DETENIDA"); parar=true; break; }
        else if(pc==0x198adc){ o.println(n+" ERROR_INTERPRETE "+cs(r0)); parar=true; break; }
        else if(pc==0x3031dc){ o.println(n+" SALIDA_FATAL"); parar=true; break; }
        else if(pc==0x198bbc && r0<0x4000000 && r0>=0x48000){ if(r0>=MONT) vuelve=false; else { o.println(n+" PEEK32 "+Long.toHexString(r0)+" = "+Long.toHexString(r32(r0))); vuelve=false; } }
        else if(pc==0x65d90||pc==0x18a414||pc==0x18a4ec||pc==0x186ad8){ o.println(n+" BLOQUEA "+Long.toHexString(pc)); vuelve=false; }
        else if((pc==0x2e8a84||pc==0x13f09a) && sorda.contains(r0)) o.println(n+" POKE_PERDIDO "+Long.toHexString(r0));
        else { String[] nm={"POKE32","PEEK16","POKE16","MODO","SAVECFA"}; long[] ad={0x2e8a84,0x736e6,0x13f09a,0x6e0b0,0x1b0654}; for(int i=0;i<5;i++) if(pc==ad[i]) o.println(n+" "+nm[i]+" "+Long.toHexString(r0)+" "+Long.toHexString(r1)); vuelve=false; }
        if(!vuelve){ // deja correr la función real: un paso para salir del gancho
          e.step(monitor); n++; pc=e.getExecutionAddress().getOffset(); continue; }
        w(e.getPCRegister().getName(),bl); pc=bl;
      }
    }
    o.println("# esperas "+esperas+" us "+us+" instr "+n+" ms_emulador "+(System.currentTimeMillis()-t0));
    byte[] des=rd(INI,(int)TAM); StringBuilder d=new StringBuilder(); int k=0;
    for(int i=0;i<TAM;i++) if(antes[i]!=des[i]) { d.append(String.format("%x:%02x>%02x ",INI+i,antes[i],des[i])); k++; }
    o.println("# DIF "+k+" "+d);
    for(String s:out.keySet()) o.println("# LOG "+s+" "+out.get(s).toString().replace("\r","").replace("\n","|"));
    o.close(); e.dispose();
  }
}
