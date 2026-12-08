"""MCP middleware stack for request and notification processing.

This module provides middleware infrastructure for MCP servers, allowing
request and notification handlers to be wrapped with cross-cutting concerns.
"""

from typing import Any, Callable, TypeAlias

import mcp.types as types
from pydantic import BaseModel

from fangorn.heartwood.logging import logger

# Type alias for pydantic BaseModel, which all Requests and Notifications inherit from
AllMCPInputTypes: TypeAlias = BaseModel
MiddlewareTypes: TypeAlias = types.Request | types.Notification | None


class MCPMiddlewareStack:
    """Class to manage middleware stacks for MCP notifications and requests."""

    def __init__(self):
        self.notification_stacks: dict[types.Notification, list[Callable]] = {
            types.CancelledNotification: [],
            types.ProgressNotification: [],
            types.InitializedNotification: [],
            types.RootsListChangedNotification: [],
        }
        self.request_stacks: dict[types.Request, list[Callable]] = {
            types.PingRequest: [],
            types.InitializeRequest: [],
            types.CompleteRequest: [],
            types.SetLevelRequest: [],
            types.GetPromptRequest: [],
            types.ListPromptsRequest: [],
            types.ListResourcesRequest: [],
            types.ListResourceTemplatesRequest: [],
            types.ReadResourceRequest: [],
            types.SubscribeRequest: [],
            types.UnsubscribeRequest: [],
            types.CallToolRequest: [],
            types.ListToolsRequest: [],
        }

    def add_notification(
        self,
        middleware: Callable,
        notification_type: type[types.Notification] = types.Notification,
    ):
        """Add middleware to notification processing stack.

        Args:
            middleware: Middleware function to add
            notification_type: Type of notification to apply middleware to
        """
        for ntype in self.notification_stacks.keys():
            if issubclass(ntype, notification_type):
                logger.trace(
                    f"Adding middleware {middleware} to notification stack {ntype}"
                )
                if middleware not in self.notification_stacks[ntype]:
                    self.notification_stacks[ntype].insert(0, middleware)

    def add_request(
        self,
        middleware: Callable,
        request_type: type[types.Request] = types.Request,
    ):
        """Add middleware to request processing stack.

        Args:
            middleware: Middleware function to add
            request_type: Type of request to apply middleware to
        """
        for rtype in self.request_stacks.keys():
            if issubclass(rtype, request_type):
                logger.trace(f"Adding middleware {middleware} to request stack {rtype}")
                self.request_stacks[rtype].insert(0, middleware)

    def push(
        self,
        middleware: Callable,
        middleware_types: MiddlewareTypes | list[MiddlewareTypes] = None,
    ):
        """Push a middleware callable onto the call stack for the specified type(s).

        Args:
            middleware: Middleware function to push. Should be an async function
                that takes a Request/Notification and a call_next callable.
            middleware_types: Type(s) to apply the middleware to.
                - None: applies to all requests and notifications
                - Single type: applies to that type and its subclasses
                - List of types: applies to all specified types

        Raises:
            ValueError: Invalid middleware type was provided
        """
        if not middleware_types:
            self.add_request(middleware)
            self.add_notification(middleware)
        elif isinstance(middleware_types, list):
            types_to_apply = set(middleware_types)
            for mtype in types_to_apply:
                self.push(middleware, mtype)
        elif issubclass(middleware_types, types.Request):
            self.add_request(middleware, middleware_types)
        elif issubclass(middleware_types, types.Notification):
            self.add_notification(middleware, middleware_types)
        else:
            raise ValueError(f"Invalid middleware type: {middleware_types}")

    async def process_request(
        self, request: types.Request, final_handler: Callable
    ) -> types.ServerResult:
        """Build and execute the middleware chain for requests.

        Args:
            request: The request to process
            final_handler: The final handler to call after all middleware

        Returns:
            The response from the handler chain
        """

        def build_chain(middlewares: list[Callable], handler: Callable) -> Callable:
            if not middlewares:
                return handler

            middleware = middlewares[0]
            remaining = middlewares[1:]
            next_handler = build_chain(remaining, handler)

            async def wrapped_handler(req: Any) -> Any:
                return await middleware(req, next_handler)

            return wrapped_handler

        chain = build_chain(self.request_stacks.get(type(request), []), final_handler)
        return await chain(request)

    async def process_notification(
        self, notification: types.ClientNotification, final_handler: Callable
    ) -> None:
        """Build and execute the middleware chain for notifications.

        Args:
            notification: The notification to process
            final_handler: The final handler to call after all middleware
        """

        def build_chain(middlewares: list[Callable], handler: Callable) -> Callable:
            if not middlewares:
                return handler

            middleware = middlewares[0]
            remaining = middlewares[1:]
            next_handler = build_chain(remaining, handler)

            async def wrapped_handler(notif: Any) -> Any:
                return await middleware(notif, next_handler)

            return wrapped_handler

        chain = build_chain(
            self.notification_stacks.get(type(notification), []), final_handler
        )
        await chain(notification)


def contextual_logging(name: str) -> Callable:
    """Create a middleware callable that names the logger for every request.

    Args:
        name: The logger name to use for contextualization

    Returns:
        A middleware function that contextualizes logging
    """

    async def contextualize(request, call_next):
        with logger.contextualize(logger_name=name):
            response = await call_next(request)
        return response

    return contextualize
