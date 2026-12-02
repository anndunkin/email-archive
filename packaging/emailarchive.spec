# PyInstaller spec: python -m PyInstaller packaging/emailarchive.spec
a = Analysis(['../emailarchive/__main__.py'], pathex=['..'], datas=[('../emailarchive/static', 'emailarchive/static')],
             hiddenimports=['pypff', 'requests', 'cryptography', 'uvicorn.logging', 'uvicorn.loops.auto', 'uvicorn.protocols.http.auto',
                            'uvicorn.protocols.http.h11_impl', 'uvicorn.lifespan.on', 'multipart'])
pyz = PYZ(a.pure)
exe = EXE(pyz, a.scripts, [], exclude_binaries=True, name='EmailArchive', console=False)
coll = COLLECT(exe, a.binaries, a.datas, name='EmailArchive')
