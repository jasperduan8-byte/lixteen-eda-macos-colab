// macOS Keychain Credential Store Adapter for Lixteen EDA
// Drop-in replacement for Win32 CredWriteW / CredReadW / DPAPI in:
//   src/lixteen/ai/ai_credential_store.cpp
// Link with: -framework Security -framework CoreFoundation

#if defined(__APPLE__)

#import <CoreFoundation/CoreFoundation.h>
#import <Security/Security.h>

#include <cstring>
#include <string>
#include <string_view>

namespace lixteen::platform::macos
{

constexpr const char* kKeychainServicePrefix = "com.lixteen.eda.v2";

bool KeychainSaveSecret(std::string_view account,
                        std::string_view secret,
                        std::string_view comment = {})
{
    if (account.empty() || secret.empty())
    {
        return false;
    }

    CFStringRef cfService = CFStringCreateWithCString(
        kCFAllocatorDefault, kKeychainServicePrefix, kCFStringEncodingUTF8);
    CFStringRef cfAccount = CFStringCreateWithBytes(
        kCFAllocatorDefault,
        reinterpret_cast<const UInt8*>(account.data()),
        static_cast<CFIndex>(account.size()),
        kCFStringEncodingUTF8,
        false);
    CFDataRef cfSecret = CFDataCreate(
        kCFAllocatorDefault,
        reinterpret_cast<const UInt8*>(secret.data()),
        static_cast<CFIndex>(secret.size()));

    CFMutableDictionaryRef query = CFDictionaryCreateMutable(
        kCFAllocatorDefault, 0,
        &kCFTypeDictionaryKeyCallBacks, &kCFTypeDictionaryValueCallBacks);
    CFDictionarySetValue(query, kSecClass, kSecClassGenericPassword);
    CFDictionarySetValue(query, kSecAttrService, cfService);
    CFDictionarySetValue(query, kSecAttrAccount, cfAccount);

    // Delete any existing entry before inserting updated secret
    SecItemDelete(query);

    CFDictionarySetValue(query, kSecValueData, cfSecret);
    CFDictionarySetValue(query, kSecAttrAccessible, kSecAttrAccessibleAfterFirstUnlock);
    if (!comment.empty())
    {
        CFStringRef cfComment = CFStringCreateWithBytes(
            kCFAllocatorDefault,
            reinterpret_cast<const UInt8*>(comment.data()),
            static_cast<CFIndex>(comment.size()),
            kCFStringEncodingUTF8,
            false);
        CFDictionarySetValue(query, kSecAttrComment, cfComment);
        CFRelease(cfComment);
    }

    const OSStatus st = SecItemAdd(query, nullptr);

    CFRelease(query);
    CFRelease(cfSecret);
    CFRelease(cfAccount);
    CFRelease(cfService);
    return st == errSecSuccess;
}

bool KeychainReadSecret(std::string_view account, std::string& out_secret)
{
    out_secret.clear();
    if (account.empty())
    {
        return false;
    }

    CFStringRef cfService = CFStringCreateWithCString(
        kCFAllocatorDefault, kKeychainServicePrefix, kCFStringEncodingUTF8);
    CFStringRef cfAccount = CFStringCreateWithBytes(
        kCFAllocatorDefault,
        reinterpret_cast<const UInt8*>(account.data()),
        static_cast<CFIndex>(account.size()),
        kCFStringEncodingUTF8,
        false);

    CFMutableDictionaryRef query = CFDictionaryCreateMutable(
        kCFAllocatorDefault, 0,
        &kCFTypeDictionaryKeyCallBacks, &kCFTypeDictionaryValueCallBacks);
    CFDictionarySetValue(query, kSecClass, kSecClassGenericPassword);
    CFDictionarySetValue(query, kSecAttrService, cfService);
    CFDictionarySetValue(query, kSecAttrAccount, cfAccount);
    CFDictionarySetValue(query, kSecReturnData, kCFBooleanTrue);
    CFDictionarySetValue(query, kSecMatchLimit, kSecMatchLimitOne);

    CFTypeRef result = nullptr;
    const OSStatus st = SecItemCopyMatching(query, &result);
    if (st == errSecSuccess && result != nullptr && CFGetTypeID(result) == CFDataGetTypeID())
    {
        CFDataRef data = static_cast<CFDataRef>(result);
        const UInt8* ptr = CFDataGetBytePtr(data);
        const CFIndex len = CFDataGetLength(data);
        if (ptr && len > 0)
        {
            out_secret.assign(reinterpret_cast<const char*>(ptr), static_cast<std::size_t>(len));
        }
    }

    if (result) CFRelease(result);
    CFRelease(query);
    CFRelease(cfAccount);
    CFRelease(cfService);
    return st == errSecSuccess && !out_secret.empty();
}

bool KeychainDeleteSecret(std::string_view account)
{
    if (account.empty())
    {
        return false;
    }

    CFStringRef cfService = CFStringCreateWithCString(
        kCFAllocatorDefault, kKeychainServicePrefix, kCFStringEncodingUTF8);
    CFStringRef cfAccount = CFStringCreateWithBytes(
        kCFAllocatorDefault,
        reinterpret_cast<const UInt8*>(account.data()),
        static_cast<CFIndex>(account.size()),
        kCFStringEncodingUTF8,
        false);

    CFMutableDictionaryRef query = CFDictionaryCreateMutable(
        kCFAllocatorDefault, 0,
        &kCFTypeDictionaryKeyCallBacks, &kCFTypeDictionaryValueCallBacks);
    CFDictionarySetValue(query, kSecClass, kSecClassGenericPassword);
    CFDictionarySetValue(query, kSecAttrService, cfService);
    CFDictionarySetValue(query, kSecAttrAccount, cfAccount);

    const OSStatus st = SecItemDelete(query);
    CFRelease(query);
    CFRelease(cfAccount);
    CFRelease(cfService);
    return st == errSecSuccess || st == errSecItemNotFound;
}

}  // namespace lixteen::platform::macos

#endif  // __APPLE__
