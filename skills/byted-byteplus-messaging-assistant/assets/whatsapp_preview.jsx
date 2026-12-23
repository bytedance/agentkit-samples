/* global React */
import {CustomPreview} from "./whatsapp_custom.jsx";
import {CarouselPreview} from "./whatsapp_carousel.jsx";

export function TemplatePreview({type, content, request, readOnly = false}) {
  if (type === 3) return <CarouselPreview content={content} request={request} readOnly={readOnly} />;
  if (type === 2) return <CustomPreview content={content} request={request} readOnly={readOnly} />;
  return <>
    <div>123456 is your verification code.{content?.body?.addSecurityRecommendation ?
      " For your security, do not share this code." : ""}</div>
    {content?.footer && <div className="wa-footer">
      This code expires in {content.footer.codeExpirationMinutes ?? "—"} minutes</div>}
    <div className="wa-copy-button">{content?.buttons?.OTP?.[0]?.buttonText}</div>
  </>;
}
