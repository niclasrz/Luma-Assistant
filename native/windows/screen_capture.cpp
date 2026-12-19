// WinRT system picker followed by one bounded frame. The callback owns bytes
// only for its duration. Cancellation releases the caller before native teardown.
#define WIN32_LEAN_AND_MEAN
#define NOMINMAX
#include <windows.h>
#include <d3d11.h>
#include <dwmapi.h>
#include <roapi.h>
#include <windows.graphics.directx.direct3d11.interop.h>
#include <windows.graphics.capture.interop.h>
#include <shobjidl_core.h>
#include <winrt/Windows.Foundation.h>
#include <winrt/Windows.Graphics.Capture.h>
#include <winrt/Windows.Graphics.DirectX.Direct3D11.h>
#include <atomic>
#include <cstdint>
#include <cstring>
#include <memory>
#include <vector>

namespace {
using namespace winrt;
using namespace winrt::Windows::Graphics::Capture;
using namespace winrt::Windows::Graphics::DirectX;
using winrt::Windows::Foundation::IAsyncInfo;
using winrt::Windows::Graphics::DirectX::Direct3D11::IDirect3DDevice;

enum Status { Ok, Cancelled, Denied, Unavailable, TooLarge, TimedOut };
using Callback = void (__stdcall *)(int, uint32_t, uint32_t, const uint8_t *);
constexpr uint64_t MaxPixels = 24000000;

struct Capture {
    explicit Capture(Callback cb) : callback(cb), cancelled(CreateEventW(nullptr, TRUE, FALSE, nullptr)) {
        if (!cancelled) throw_last_error();
    }

    void finish(Status status, uint32_t width = 0, uint32_t height = 0, const uint8_t *bytes = nullptr) {
        if (auto notify = callback.exchange(nullptr)) notify(status, width, height, bytes);
    }

    std::atomic<Callback> callback;
    handle cancelled;
    IAsyncInfo picker{nullptr};
};

bool bounded(int width, int height) {
    return width > 0 && height > 0 && uint64_t(width) * height <= MaxPixels;
}

void take_frame(const GraphicsCaptureItem &item, const std::shared_ptr<Capture> &job) {
    auto size = item.Size();
    if (!bounded(size.Width, size.Height)) {
        job->finish(TooLarge);
        return;
    }

    com_ptr<ID3D11Device> device;
    com_ptr<ID3D11DeviceContext> context;
    auto flags = D3D11_CREATE_DEVICE_BGRA_SUPPORT;
    auto hr = D3D11CreateDevice(nullptr, D3D_DRIVER_TYPE_HARDWARE, nullptr, flags,
                               nullptr, 0, D3D11_SDK_VERSION, device.put(), nullptr, context.put());
    if (FAILED(hr)) {
        device = nullptr;
        context = nullptr;
        check_hresult(D3D11CreateDevice(nullptr, D3D_DRIVER_TYPE_WARP, nullptr, flags,
                                       nullptr, 0, D3D11_SDK_VERSION, device.put(), nullptr, context.put()));
    }

    com_ptr<::IInspectable> inspectable;
    check_hresult(CreateDirect3D11DeviceFromDXGIDevice(device.as<IDXGIDevice>().get(), inspectable.put()));
    auto ready = std::make_shared<handle>(CreateEventW(nullptr, FALSE, FALSE, nullptr));
    if (!*ready) throw_last_error();
    auto pool = Direct3D11CaptureFramePool::CreateFreeThreaded(
        inspectable.as<IDirect3DDevice>(), DirectXPixelFormat::B8G8R8A8UIntNormalized, 1, size);
    auto handler = pool.FrameArrived(auto_revoke, [ready](auto const &, auto const &) {
        SetEvent(ready->get());
    });
    auto session = pool.CreateCaptureSession(item);
    session.IsCursorCaptureEnabled(false);
    DwmFlush();
    session.StartCapture();

    HANDLE events[]{job->cancelled.get(), ready->get()};
    std::vector<uint8_t> pixels;
    Direct3D11CaptureFrame frame{nullptr};
    auto outcome = WaitForMultipleObjects(2, events, FALSE, 3500);
    if (outcome == WAIT_OBJECT_0 + 1) frame = pool.TryGetNextFrame();
    if (!frame) {
        session.Close();
        handler.revoke();
        pool.Close();
        job->finish(outcome == WAIT_OBJECT_0 ? Cancelled : TimedOut);
        return;
    }
    size = frame.ContentSize();
    com_ptr<ID3D11Texture2D> surface;
    check_hresult(frame.Surface().as<::Windows::Graphics::DirectX::Direct3D11::IDirect3DDxgiInterfaceAccess>()
                      ->GetInterface(__uuidof(ID3D11Texture2D), surface.put_void()));
    D3D11_TEXTURE2D_DESC desc{};
    surface->GetDesc(&desc);
    if (!bounded(size.Width, size.Height) || uint32_t(size.Width) > desc.Width || uint32_t(size.Height) > desc.Height) {
        frame.Close();
        session.Close();
        handler.revoke();
        pool.Close();
        job->finish(TooLarge);
        return;
    }
    desc.Width = size.Width;
    desc.Height = size.Height;
    desc.Usage = D3D11_USAGE_STAGING;
    desc.BindFlags = 0;
    desc.CPUAccessFlags = D3D11_CPU_ACCESS_READ;
    desc.MiscFlags = 0;
    com_ptr<ID3D11Texture2D> staging;
    check_hresult(device->CreateTexture2D(&desc, nullptr, staging.put()));
    D3D11_BOX box{0, 0, 0, desc.Width, desc.Height, 1};
    context->CopySubresourceRegion(staging.get(), 0, 0, 0, 0, surface.get(), 0, &box);

    const size_t row = size_t(desc.Width) * 4;
    pixels.resize(row * desc.Height);
    D3D11_MAPPED_SUBRESOURCE mapped{};
    check_hresult(context->Map(staging.get(), 0, D3D11_MAP_READ, 0, &mapped));
    for (uint32_t y = 0; y < desc.Height; ++y) {
        std::memcpy(pixels.data() + y * row, static_cast<const uint8_t *>(mapped.pData) + y * size_t(mapped.RowPitch), row);
    }
    context->Unmap(staging.get(), 0);
    surface = nullptr;
    frame.Close();
    session.Close();
    handler.revoke();
    pool.Close();

    if (WaitForSingleObject(job->cancelled.get(), 0) == WAIT_OBJECT_0) job->finish(Cancelled);
    else job->finish(Ok, desc.Width, desc.Height, pixels.data());
}

fire_and_forget pick(HWND parent, std::shared_ptr<Capture> job) {
    try {
        if (!GraphicsCaptureSession::IsSupported()) {
            job->finish(Unavailable);
            co_return;
        }
        GraphicsCapturePicker picker;
        check_hresult(picker.as<IInitializeWithWindow>()->Initialize(parent));
        auto picking = picker.PickSingleItemAsync();
        job->picker = picking.as<IAsyncInfo>();
        auto item = co_await picking;
        job->picker = nullptr;
        if (!item || WaitForSingleObject(job->cancelled.get(), 0) == WAIT_OBJECT_0) {
            job->finish(Cancelled);
            co_return;
        }
        co_await resume_background();
        take_frame(item, job);
    } catch (const hresult_error &error) {
        job->finish(error.code() == E_ACCESSDENIED ? Denied : Unavailable);
    } catch (...) {
        job->finish(Unavailable);
    }
}

fire_and_forget capture_window(HWND window, DWORD expected_pid, std::shared_ptr<Capture> job) {
    try {
        DWORD actual_pid = 0;
        if (!GraphicsCaptureSession::IsSupported() || !IsWindowVisible(window) || IsIconic(window)
            || !GetWindowThreadProcessId(window, &actual_pid) || actual_pid != expected_pid
            || actual_pid == GetCurrentProcessId()) {
            job->finish(Unavailable);
            co_return;
        }
        DWORD affinity = 0;
        if (GetWindowDisplayAffinity(window, &affinity) && affinity != WDA_NONE) {
            job->finish(Denied);
            co_return;
        }
        const auto factory = get_activation_factory<GraphicsCaptureItem, IGraphicsCaptureItemInterop>();
        GraphicsCaptureItem item{nullptr};
        check_hresult(factory->CreateForWindow(window, guid_of<GraphicsCaptureItem>(), put_abi(item)));
        co_await resume_background();
        take_frame(item, job);
    } catch (const hresult_error &error) {
        job->finish(error.code() == E_ACCESSDENIED ? Denied : Unavailable);
    } catch (...) {
        job->finish(Unavailable);
    }
}

class Apartment {
public:
    Apartment() : result(RoInitialize(RO_INIT_SINGLETHREADED)) {}
    ~Apartment() { if (SUCCEEDED(result)) RoUninitialize(); }
    HRESULT result;
};
} // namespace

extern "C" __declspec(dllexport) void *luma_capture_start(
    HWND parent, HWND target, DWORD target_pid, Callback callback) noexcept {
    try {
        thread_local Apartment apartment;
        winrt::check_hresult(apartment.result);
        auto handle = std::make_unique<std::shared_ptr<Capture>>(std::make_shared<Capture>(callback));
        if (target) capture_window(target, target_pid, *handle);
        else pick(parent, *handle);
        return handle.release();
    } catch (...) {
        callback(Unavailable, 0, 0, nullptr);
        return nullptr;
    }
}

extern "C" __declspec(dllexport) void luma_capture_close(void *handle, bool cancel) noexcept {
    if (!handle) return;
    std::unique_ptr<std::shared_ptr<Capture>> retained(static_cast<std::shared_ptr<Capture> *>(handle));
    auto job = *retained;
    if (cancel) {
        SetEvent(job->cancelled.get());
        try { if (job->picker) job->picker.Cancel(); } catch (...) {}
        job->finish(Cancelled);
    }
}
