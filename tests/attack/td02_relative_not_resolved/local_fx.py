import runpy
import sys
sys.argv = ['fx.py'] + sys.argv[1:]
runpy.run_path('@@SERVERS@@/fx.py', run_name='__main__')
