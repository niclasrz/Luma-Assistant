#define WIN32_LEAN_AND_MEAN
#include <windows.h>
#include <aclapi.h>
#include <shellapi.h>
#include <shobjidl.h>
#include <wrl/client.h>
#include <vector>

using Microsoft::WRL::ComPtr;

extern "C" __declspec(dllexport) bool luma_owned_file(const wchar_t *path) {
    HANDLE token = nullptr;
    if (!OpenProcessToken(GetCurrentProcess(), TOKEN_QUERY, &token)) return false;
    DWORD length = 0;
    GetTokenInformation(token, TokenUser, nullptr, 0, &length);
    std::vector<BYTE> user(length);
    bool known = length && GetTokenInformation(token, TokenUser, user.data(), length, &length);
    CloseHandle(token);
    if (!known) return false;

    PSID owner = nullptr;
    PSECURITY_DESCRIPTOR descriptor = nullptr;
    if (GetNamedSecurityInfoW(path, SE_FILE_OBJECT, OWNER_SECURITY_INFORMATION, &owner,
                              nullptr, nullptr, nullptr, &descriptor) != ERROR_SUCCESS) return false;
    bool owned = owner && EqualSid(owner, reinterpret_cast<TOKEN_USER *>(user.data())->User.Sid);
    LocalFree(descriptor);
    return owned;
}

static bool recycle(const wchar_t *path) {
    DWORD attributes = GetFileAttributesW(path);
    if (attributes & (FILE_ATTRIBUTE_DIRECTORY | FILE_ATTRIBUTE_REPARSE_POINT |
                      FILE_ATTRIBUTE_SYSTEM | FILE_ATTRIBUTE_OFFLINE) || !luma_owned_file(path)) return false;

    ComPtr<IFileOperation> operation;
    ComPtr<IShellItem> file;
    BOOL aborted = TRUE;
    return SUCCEEDED(CoCreateInstance(CLSID_FileOperation, nullptr, CLSCTX_INPROC_SERVER,
                                        IID_PPV_ARGS(&operation))) &&
        SUCCEEDED(SHCreateItemFromParsingName(path, nullptr, IID_PPV_ARGS(&file))) &&
        SUCCEEDED(operation->SetOperationFlags(FOFX_RECYCLEONDELETE | FOFX_EARLYFAILURE |
                  FOF_NORECURSION | FOF_NOERRORUI | FOF_SILENT | FOF_WANTNUKEWARNING)) &&
        SUCCEEDED(operation->DeleteItem(file.Get(), nullptr)) &&
        SUCCEEDED(operation->PerformOperations()) &&
        SUCCEEDED(operation->GetAnyOperationsAborted(&aborted)) && !aborted &&
        GetFileAttributesW(path) == INVALID_FILE_ATTRIBUTES && GetLastError() == ERROR_FILE_NOT_FOUND;
}

extern "C" __declspec(dllexport) bool luma_recycle(const wchar_t *path) {
    if (FAILED(CoInitializeEx(nullptr, COINIT_APARTMENTTHREADED))) return false;
    bool success = recycle(path);
    CoUninitialize();
    return success;
}
