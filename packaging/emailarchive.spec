# PyInstaller spec: python -m PyInstaller packaging/emailarchive.spec
a = Analysis(['../emailarchive/__main__.py'], pathex=['..'], datas=[('../emailarchive/static', 'emailarchive/static')],
             hiddenimports=['pypff', 'requests', 'cryptography', 'uvicorn.logging', 'uvicorn.loops.auto', 'uvicorn.protocols.http.auto',
                            'uvicorn.protocols.http.h11_impl', 'uvicorn.lifespan.on', 'multipart', 'webview', 'webview.platforms.edgechromium', 'clr_loader', 'pythonnet', 'proxy_tools', 'bottle'])
pyz = PYZ(a.pure)
exe = EXE(pyz, a.scripts, [], exclude_binaries=True, name='EmailArchive', console=False)
coll = COLLECT(exe, a.binaries, a.datas, name='EmailArchive')
