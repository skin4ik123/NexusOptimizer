// Nexus Optimizer portable host, AGPL-3.0. Always run the bundled application.
// The interpreter, Python modules and Qt plugins are located next to this EXE.
#define WIN32_LEAN_AND_MEAN
#define _WIN32_WINNT 0x0A00
#include <windows.h>
#include <shellapi.h>
#include <wchar.h>
#include <stdlib.h>

#define CAP 32768
static wchar_t self[CAP], base[CAP], runtime[CAP], library[CAP], script[CAP];
static wchar_t pyside[CAP], plugins[CAP], platform[CAP], config[CAP];
typedef int (__cdecl *PyMain)(int, wchar_t **);
static int fail(const wchar_t *why, DWORD code) {
    wchar_t msg[512];
    swprintf(msg, 512, L"%ls\nPlease extract the entire archive to a local folder.\nWindows error %lu", why, code);
    MessageBoxW(NULL, msg, L"Nexus Optimizer", MB_ICONERROR | MB_OK);
    return 1;
}
static BOOL path(wchar_t *target, const wchar_t *suffix) {
    int n=swprintf(target, CAP, L"%ls%ls", base, suffix);
    return n>0 && n<CAP;
}

int WINAPI wWinMain(HINSTANCE inst, HINSTANCE prev, PWSTR cmd, int show) {
    (void)inst; (void)prev; (void)cmd; (void)show;
    DWORD n=GetModuleFileNameW(NULL,self,CAP);
    if (!n || n>=CAP) return fail(L"Application path is unavailable.", GetLastError());
    wcscpy(base,self);
    wchar_t *end=wcsrchr(base,L'\\');
    if (!end) return fail(L"Application directory is unavailable.", ERROR_BAD_PATHNAME);
    end[1]=L'\0';
    if (!path(runtime, L"runtime") || !path(library,L"runtime\\python313.dll") ||
        !path(config,L"runtime\\python313._pth") || !path(script,L"app\\NexusPDFOptimizer.py") ||
        !path(pyside, L"runtime\\lib\\PySide6") || !path(plugins, L"runtime\\lib\\PySide6\\plugins") ||
        !path(platform, L"runtime\\lib\\PySide6\\plugins\\platforms"))
        return fail(L"Application path is too long.", ERROR_FILENAME_EXCED_RANGE);
    DWORD attr=GetFileAttributesW(script);
    if (attr==INVALID_FILE_ATTRIBUTES || attr & FILE_ATTRIBUTE_DIRECTORY)
        return fail(L"Missing app\\NexusPDFOptimizer.py.", ERROR_FILE_NOT_FOUND);
    if (GetFileAttributesW(config)==INVALID_FILE_ATTRIBUTES)
        return fail(L"Missing Python path configuration.", ERROR_FILE_NOT_FOUND);
    if (!SetDefaultDllDirectories(LOAD_LIBRARY_SEARCH_DEFAULT_DIRS) ||
        !AddDllDirectory(runtime) || !AddDllDirectory(pyside))
        return fail(L"Cannot configure runtime search paths.",GetLastError());
    if (!SetEnvironmentVariableW(L"QT_PLUGIN_PATH", plugins) ||
        !SetEnvironmentVariableW(L"QT_QPA_PLATFORM_PLUGIN_PATH", platform) ||
        !SetEnvironmentVariableW(L"QT_QPA_PLATFORM", L"windows"))
        return fail(L"Cannot configure the bundled Qt runtime.",GetLastError());
    if (!GetEnvironmentVariableW(L"NEXUS_MULTI",NULL,0))
        SetEnvironmentVariableW(L"NEXUS_SINGLE",L"1");

    HMODULE python=LoadLibraryExW(library,NULL,LOAD_LIBRARY_SEARCH_DLL_LOAD_DIR | LOAD_LIBRARY_SEARCH_DEFAULT_DIRS);
    if (!python) return fail(L"Cannot load runtime\\python313.dll.", GetLastError());
    union { FARPROC proc; PyMain run; } py;
    py.proc=GetProcAddress(python,"Py_Main");
    if (!py.proc) return fail(L"Incompatible Python runtime.", GetLastError());
    int count=0;
    wchar_t **argv=CommandLineToArgvW(GetCommandLineW(),&count);
    if (!argv || count<1) return fail(L"Cannot read arguments.", GetLastError());
    wchar_t **args=calloc((size_t)count+6,sizeof(*args));
    if (!args) return fail(L"Insufficient memory.", ERROR_OUTOFMEMORY);
    int k=0;
    args[k++]=self;
    args[k++]=L"-I";
    args[k++]=L"-B";
    args[k++]=L"--";
    args[k++]=script;
    // The app restarts children with [sys.executable, __file__, ...].
    // Remove only the exact redundant path. Input after script is application data.
    int first=count>1 && CompareStringOrdinal(argv[1],-1,script,-1,TRUE)==CSTR_EQUAL ? 2 : 1;
    for(int i=first;i<count;++i) args[k++]=argv[i];
    int rc=py.run(k,args);
    free(args);
    LocalFree(argv);
    return rc;
}
