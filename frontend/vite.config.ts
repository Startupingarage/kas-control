import {readFileSync} from 'node:fs';
import {defineConfig} from 'vite';

export default defineConfig({
  base:'./',
  build:{rolldownOptions:{input:['index.html','phone.html']}},
  plugins:[{
    name:'tactile-notices',
    generateBundle(){
      for(const file of ['LICENSE','BigShoulders-OFL.txt']){
        this.emitFile({type:'asset',fileName:'licenses/tactile/'+file,
          source:readFileSync(new URL('./src/tactile/odometer/'+file,import.meta.url))});
      }
    },
  }],
});
